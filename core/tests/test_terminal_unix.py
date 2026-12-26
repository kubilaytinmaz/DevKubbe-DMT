# SPDX-License-Identifier: MIT
# Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx2 as httpx
import pytest

from pcc.paths import AppPaths
from pcc.services import RuntimeConfig, Services
from pcc.terminal import catalog
from pcc.terminal.conpty import ConPtyError, default_env
from pcc.terminal.service import BUFFER_BYTES, TerminalError

if sys.platform == "win32":
    pytest.skip("Unix pty", allow_module_level=True)

STOPPED = (-signal.SIGHUP, -signal.SIGKILL)


def wait_for(cond: Callable[[], bool], timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path(f"/proc/{pid}/stat")
    return not stat.exists() or stat.read_text().rpartition(")")[2].split()[0] != "Z"


@pytest.fixture
def start() -> Iterator[Callable]:
    from pcc.terminal.unixpty import UnixPty

    opened = []

    def _start(script: str, **kw):
        pty = UnixPty(["sh", "-c", script], **{"cwd": None, "env": default_env(), "cols": 80, "rows": 24} | kw)
        opened.append(pty)
        return pty

    yield _start
    for pty in opened:
        pty.close()


def read_all(pty) -> bytes:
    out = b""
    while chunk := pty.read():
        out += chunk
    return out


def read_until(pty, text: bytes) -> bytes:
    out = b""
    while text not in out:
        chunk = pty.read()
        assert chunk, out
        out += chunk
    return out


def pid_from(pty) -> int:
    return int(read_until(pty, b"-\r\n").split(b"pid-")[1].split(b"-")[0])


def text_of(svc: Services, sid: str) -> str:
    return svc.terminal.session(sid).read_from(0, BUFFER_BYTES)[0].decode("utf-8", "replace")


def open_sh(svc: Services, **kw) -> str:
    sid = svc.terminal.open("sh", **kw)["id"]
    svc.terminal.send(sid, "echo ready-$((40+2))\r")
    assert wait_for(lambda: "ready-42" in text_of(svc, sid))
    return sid


def test_program_gets_a_controlling_terminal_of_the_given_size(start) -> None:
    pty = start("test -t 0 && test -t 1 && test -t 2 && stty size </dev/tty", cols=101, rows=33)
    assert pty.wait(10_000)
    assert read_until(pty, b"33 101") and pty.exit_code() == 0


def test_programs_can_read_and_write_on_every_descriptor(start) -> None:
    pty = start("for fd in 0 1 2; do echo out-$fd >&$fd; read line <&$fd; echo got-$line; done")
    pty.write(b"a\rb\rc\r")
    out = read_until(pty, b"got-c")
    assert all(text in out for text in (b"out-0", b"got-a", b"out-1", b"got-b", b"out-2"))


def test_resize_reaches_the_program_and_is_clamped(start) -> None:
    pty = start("trap 'stty size; exit' WINCH; echo ready; while :; do sleep 0.05; done")
    read_until(pty, b"ready")
    pty.resize(5000, 0)
    assert b"1 1000" in read_until(pty, b"1000")
    assert (pty.cols, pty.rows) == (5000, 0)


def test_exit_codes(start) -> None:
    for script, code in (("exit 0", 0), ("exit 7", 7), ("kill -TERM $$", -15)):
        pty = start(script)
        assert pty.wait(10_000) and not pty.alive() and pty.exit_code() == code


def test_running_program_has_no_exit_code(start) -> None:
    pty = start("sleep 30")
    assert pty.alive() and not pty.wait(50) and pty.exit_code() is None


def test_all_output_is_read_after_the_program_ends(start) -> None:
    pty = start("i=0; while [ $i -lt 2000 ]; do echo line-$i; i=$((i+1)); done")
    chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: chunks.append(read_all(pty)))
    reader.start()
    assert pty.wait(20_000)
    pty.close_console()
    reader.join(10)
    assert not reader.is_alive()
    assert b"".join(chunks).split() == [f"line-{i}".encode() for i in range(2000)]


@pytest.mark.parametrize("detach", ["", "nohup ", "setsid "])
def test_everything_the_session_started_is_stopped(start, detach: str, tmp_path: Path) -> None:
    pty = start(f"{detach}sh -c 'echo pid-$$-; sleep 60' 2>&1 | cat & wait", cwd=str(tmp_path))
    child = pid_from(pty)
    assert running(child)
    pty.terminate()
    assert pty.wait(5_000) and pty.exit_code() in STOPPED
    assert wait_for(lambda: not running(child))


def test_a_shell_cannot_start_programs_while_it_is_being_stopped(start, tmp_path: Path) -> None:
    log = tmp_path / "log"
    pty = start(f"while :; do sleep 60 & echo $! >>{log}; wait; done")
    assert wait_for(lambda: log.exists() and log.read_text().endswith("\n"))
    pty.terminate()
    assert pty.wait(5_000) and pty.exit_code() in STOPPED
    pids = log.read_text().split()
    assert len(pids) == 1 and wait_for(lambda: not running(int(pids[0])))


def test_a_program_can_save_its_work_before_it_is_stopped(start, tmp_path: Path) -> None:
    saved = tmp_path / "saved"
    pty = start(f"trap 'echo yes >{saved}; exit 3' HUP; echo ready; while :; do sleep 0.05; done")
    read_until(pty, b"ready")
    pty.terminate()
    assert pty.wait(5_000) and pty.exit_code() == 3
    assert saved.read_text() == "yes\n"


@pytest.mark.parametrize("ending", ["close", "exit"])
def test_programs_inside_the_shell_can_save_too(start, tmp_path: Path, ending: str) -> None:
    saved = tmp_path / "saved"
    child = f"trap 'sleep 0.2; echo yes >{saved}; exit' HUP; echo ready; while :; do sleep 0.05; done"
    pty = start(f'sh -c "{child}" & read line')
    read_until(pty, b"ready")
    if ending == "exit":
        pty.write(b"\r")
        assert pty.wait(5_000)
    pty.close()
    assert saved.read_text() == "yes\n"


def test_a_script_does_not_go_on_when_it_is_stopped(start, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    marker, sent, kill = tmp_path / "next", [], os.kill
    pty = start(f"sh -c 'echo ready; exec sleep 60'; echo next >{marker}; sleep 5")
    read_until(pty, b"ready")
    monkeypatch.setattr(os, "kill", lambda pid, number: (sent.append(number), kill(pid, number)))
    pty.terminate()
    monkeypatch.undo()
    assert sent[:6] == [signal.SIGSTOP] * 2 + [signal.SIGHUP] * 2 + [signal.SIGCONT] * 2
    assert not marker.exists()


def test_sessions_that_end_together_share_the_process_listing(start, monkeypatch: pytest.MonkeyPatch) -> None:
    from pcc.terminal import unixpty

    name = "_linux_processes" if sys.platform == "linux" else "_other_processes"
    listing, listings = getattr(unixpty, name), []
    monkeypatch.setattr(unixpty, name, lambda: (listings.append(1), time.sleep(0.1), listing())[2])
    ptys = [start("echo ready; sleep 60") for _ in range(8)]
    for pty in ptys:
        read_until(pty, b"ready")
    threads = [threading.Thread(target=pty.terminate) for pty in ptys]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(listings) <= 16


def test_a_program_that_ignores_the_hangup_is_killed(start) -> None:
    pty = start("trap '' HUP; echo ready; while :; do sleep 0.05; done")
    read_until(pty, b"ready")
    pty.terminate()
    assert pty.wait(5_000) and pty.exit_code() == -signal.SIGKILL


def test_a_program_that_refuses_signals_is_listed_only_briefly(start, monkeypatch: pytest.MonkeyPatch) -> None:
    pty = start("sleep 60 & echo pid-$!-; wait")
    child, listings = pid_from(pty), []
    members, kill = pty._members, os.kill

    def refuse(pid: int, number: int) -> None:
        if pid == child:
            raise PermissionError
        kill(pid, number)

    monkeypatch.setattr(pty, "_members", lambda: listings.append(1) or members())
    monkeypatch.setattr(os, "kill", refuse)
    pty.terminate()
    monkeypatch.undo()
    assert pty.wait(5_000) and len(listings) <= 8


def test_starting_a_program_runs_no_python_in_the_new_process(start, tmp_path: Path) -> None:
    active, ran = [True], tmp_path / "ran"
    os.register_at_fork(after_in_child=lambda: active and ran.touch())
    try:
        assert start("exit 0").wait(5_000)
    finally:
        active.clear()
    assert not ran.exists()


def test_background_program_is_stopped_when_the_shell_exits(start) -> None:
    pty = start("sleep 60 & echo pid-$!-")
    child = pid_from(pty)
    assert pty.wait(5_000)
    pty.close_console()
    assert read_all(pty) == b""
    assert wait_for(lambda: not running(child))


def test_output_left_when_the_program_has_ended_is_still_read(start) -> None:
    pty = start("echo tail")
    assert pty.wait(5_000)
    pty.close_console()
    assert read_all(pty) == b"tail\r\n"


def test_close_does_not_wait_for_a_program_that_escaped(start) -> None:
    pty = start("(env -i setsid sh -c 'echo pid-$$-; exec sleep 30' &); sleep 30")
    escaped = pid_from(pty)
    threads = [threading.Thread(target=pty.read, daemon=True), threading.Thread(target=pty.close, daemon=True)]
    for thread in threads:
        thread.start()
    threads[1].join(5)
    closed = not threads[1].is_alive()
    os.kill(escaped, signal.SIGKILL)
    assert closed


@pytest.mark.skipif(sys.platform != "linux", reason="/proc")
@pytest.mark.parametrize("shell_exits", [True, False])
def test_a_detached_program_is_stopped_with_the_session(start, shell_exits: bool) -> None:
    pty = start("(setsid sh -c 'echo pid-$$-; exec sleep 60' &); read line")
    child = pid_from(pty)
    if shell_exits:
        pty.write(b"\r")
        assert pty.wait(5_000)
    pty.close()
    assert wait_for(lambda: not running(child))


def test_only_live_members_of_the_session_are_killed(start, monkeypatch: pytest.MonkeyPatch) -> None:
    pty = start("trap '' HUP; sleep 60 & echo pid-$!-; wait")
    child, vanished = pid_from(pty), 2**22 + 1
    signals = []
    members = pty._members
    monkeypatch.setattr(pty, "_members", lambda: members() | {vanished})
    kill = os.kill

    def record(pid: int, number: int) -> None:
        signals.append((pid, number))
        kill(pid, number)

    monkeypatch.setattr(os, "kill", record)
    pty.terminate()
    assert {pid for pid, number in signals if number == signal.SIGKILL} == {pty.pid, child}


def test_an_empty_process_listing_does_not_leave_the_session_running(start, monkeypatch: pytest.MonkeyPatch) -> None:
    from pcc.terminal import unixpty

    pty = start("echo ready; sleep 60")
    read_until(pty, b"ready")
    monkeypatch.setattr(unixpty, "_linux_processes" if sys.platform == "linux" else "_other_processes", dict)
    pty.terminate()
    assert pty.wait(5_000)


@pytest.mark.parametrize("failures", [1, 2, 99])
def test_a_failed_process_listing_does_not_leave_the_session_running(
        start, monkeypatch: pytest.MonkeyPatch, failures: int) -> None:
    pty = start("sleep 60")
    members, calls = pty._members, []

    def listing() -> set[int]:
        calls.append(1)
        if len(calls) <= failures:
            raise subprocess.TimeoutExpired("ps", 5)
        return members()

    monkeypatch.setattr(pty, "_members", listing)
    pty.terminate()
    assert pty.wait(5_000) and pty.exit_code() in STOPPED


def test_erase_removes_a_whole_multibyte_letter(start) -> None:
    pty = start("echo ready; read line; printf '[%s]' \"$line\"")
    read_until(pty, b"ready")
    pty.write("aş\x7fb\r".encode())
    assert b"[ab]" in read_until(pty, b"]")


def test_close_releases_a_waiting_reader_and_writer(start) -> None:
    pty = start("stty raw -echo; echo ready; sleep 60")
    read_until(pty, b"ready")
    before = threading.active_count()
    threads = [threading.Thread(target=pty.read), threading.Thread(target=pty.write, args=(b"x" * 1_000_000,))]
    for thread in threads:
        thread.start()
    time.sleep(0.2)
    assert all(thread.is_alive() for thread in threads)
    pty.close()
    for thread in threads:
        thread.join(5)
    assert threading.active_count() == before
    pty.close()
    pty.write(b"x")
    pty.resize(10, 10)
    pty.terminate()
    assert pty.read() == b""


def test_no_file_descriptors_or_zombies_are_left(start) -> None:
    fds = Path("/dev/fd")
    before = len(list(fds.iterdir()))
    for _ in range(10):
        pty = start("echo x")
        pty.wait()
        pty.close()
        with pytest.raises(ChildProcessError):
            os.waitpid(pty.pid, os.WNOHANG)
    assert len(list(fds.iterdir())) == before


def test_start_errors_are_reported(start, tmp_path: Path) -> None:
    from pcc.terminal.unixpty import UnixPty

    options = {"env": default_env(), "cols": 80, "rows": 24}
    for argv, cwd in (([], None), ([str(tmp_path / "missing")], None), ([str(tmp_path)], None),
                      (["sh"], str(tmp_path / "missing")), (["sh", "a\0b"], None)):
        with pytest.raises(ConPtyError):
            UnixPty(argv, cwd=cwd, **options)


def test_the_users_shell_comes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHELL", "/usr/bin/zsh")
    ids = [shell.id for shell in catalog.shell_tools()]
    assert ids == ["zsh", "bash", "fish", "sh", "pwsh"]
    monkeypatch.delenv("SHELL")
    assert catalog.shell_tools()[0].id == "bash"


def test_server_mode_refuses_terminal(paths: AppPaths) -> None:
    cfg = RuntimeConfig(boot_id="srv000000001", token="t" * 20, mode="server", secret_key=bytes(range(32)))
    server = Services(paths, cfg)
    server.init_storage()
    try:
        for call in (server.terminal.tools, server.terminal.list, lambda: server.terminal.open("sh")):
            with pytest.raises(TerminalError, match="yalnız masaüstü"):
                call()
    finally:
        server.db.close_all()


def test_service_runs_a_shell_session(svc: Services, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PCC_TOKEN", "core-token")
    tools = {tool["id"]: tool for tool in svc.terminal.tools()["tools"]}
    assert tools["sh"]["available"] and "cmd" not in tools
    sid = open_sh(svc, cwd=str(tmp_path), title="Build")
    svc.terminal.send(sid, "pwd; echo \"[$PCC_TOKEN][$TERM_PROGRAM]\"; exit 3\r")
    assert wait_for(lambda: svc.terminal.get(sid)["state"] == "exited")
    out = text_of(svc, sid)
    assert str(tmp_path) in out and "[][DevKubbe]" in out
    assert svc.terminal.get(sid)["exit_code"] == 3
    new = svc.terminal.restart(sid)
    assert new["title"] == "Build" and new["cwd"] == str(tmp_path)


def test_service_closes_and_shuts_down_sessions(svc: Services) -> None:
    first, second, third = open_sh(svc), open_sh(svc), open_sh(svc)
    svc.terminal.close(first)
    assert wait_for(lambda: svc.terminal.get(first)["state"] == "exited")
    svc.terminal.close(first)
    with pytest.raises(TerminalError):
        svc.terminal.get(first)
    svc.terminal.shutdown()
    assert all(svc.terminal.get(sid)["state"] == "exited" for sid in (second, third))


def test_shutdown_ends_all_sessions_at_once(svc: Services) -> None:
    together = threading.Barrier(2, timeout=5)
    for sid in (open_sh(svc), open_sh(svc)):
        pty = svc.terminal.session(sid).pty
        pty.terminate = lambda end=pty.terminate: (together.wait(), end())
    svc.terminal.shutdown()
    assert not together.broken and svc.terminal.running_count() == 0


def test_quitting_the_core_ends_sessions_while_a_stream_is_open(tmp_path: Path) -> None:
    token = "t" * 40
    env = {name: value for name, value in os.environ.items() if not name.startswith("PCC_")}
    env |= {"PCC_DATA_DIR": str(tmp_path / "data"), "PCC_TOKEN": token, "PCC_STDIN_CONTROL": "1"}
    core = subprocess.Popen([sys.executable, "-m", "pcc"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    try:
        url = f"http://127.0.0.1:{json.loads(core.stdout.readline())['port']}/api/terminal/sessions"
        with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=30) as client:
            sid = client.post(url, json={"tool": "sh"}).json()["id"]
            saved = tmp_path / "pid"
            client.post(f"{url}/{sid}/input", json={"data": f"echo $$ >{saved}\r"})
            assert wait_for(lambda: saved.exists() and saved.read_text().endswith("\n"))
            with client.stream("GET", f"{url}/{sid}/stream") as stream:
                chunks = stream.iter_raw()
                assert next(chunks)
                core.stdin.write(b"shutdown\n")
                core.stdin.flush()
                assert wait_for(lambda: not running(int(saved.read_text())), 4)
                chunks.close()
        assert core.wait(20) == 0
    finally:
        core.kill()
        core.communicate()
