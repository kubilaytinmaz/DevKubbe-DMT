# SPDX-License-Identifier: MIT
# Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
"""Terminal oturumları (yalnız masaüstü çekirdeği).

Oturumlar bu çekirdek sürecine bağlıdır: DevKubbe kapanınca (çekirdek durunca) hepsi sonlanır, alt süreçleri dahil
(`conpty.py` Job nesnesi, `unixpty.py`). Pencere tepsiye gizlenince oturumlar çalışmaya devam eder; arayüz yeniden
açılınca çıktı geçmişi (son ~2 MB) yeniden okunur ve canlı akışa kaldığı yerden bağlanılır.

Denetim kaydı (kural 5): oturum açma/kapanma kaydedilir; yazılan tuşlar ve çıktı ASLA kaydedilmez (parola, belirteç).
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pcc.terminal import catalog
from pcc.terminal.conpty import IS_WINDOWS, ConPty, ConPtyError, default_env
from pcc.timeutil import now_iso

if IS_WINDOWS:
    Pty = ConPty
else:
    from pcc.terminal.unixpty import UnixPty as Pty

if TYPE_CHECKING:
    from pcc.services import Services

log = logging.getLogger("pcc.terminal")

MAX_SESSIONS = 24            # listedeki (çalışan + bitmiş) oturum
MAX_RUNNING = 12
BUFFER_BYTES = 2 * 1024 * 1024
CHUNK_BYTES = 64 * 1024
MAX_INPUT_BYTES = 256 * 1024
MAX_TITLE = 60
AGENTS_KEY = "terminal.agents"


class TerminalError(ValueError):
    """Kullanıcıya gösterilecek Türkçe hata (400)."""


@dataclass
class Session:
    id: str
    tool: str
    kind: str                       # ai | shell | custom
    label: str                      # araç adı (Claude Code…)
    title: str                      # sekme adı (kullanıcı değiştirebilir)
    cwd: str
    command: str                    # gösterim: başlatılan komut satırı
    project_id: int | None
    project_name: str | None
    created_at: str
    argv: list[str] = field(repr=False)
    extra_args: tuple[str, ...] = field(default=(), repr=False)  # çekirdeğin eklediği (yeniden başlatınca da verilir)
    pty: Pty | None = field(default=None, repr=False)
    state: str = "running"          # running | exited
    exit_code: int | None = None
    exited_at: str | None = None
    cols: int = 120
    rows: int = 30
    last_output_at: str | None = None
    last_output_mono: float = 0.0
    buf: bytearray = field(default_factory=bytearray, repr=False)
    base: int = 0                   # buf[0]'ın akıştaki mutlak konumu
    closing: bool = False
    remove_on_exit: bool = False
    pump: threading.Thread | None = field(default=None, repr=False)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list, repr=False)

    @property
    def total(self) -> int:
        return self.base + len(self.buf)

    def append(self, chunk: bytes) -> None:
        with self.lock:
            self.buf += chunk
            if len(self.buf) > BUFFER_BYTES:
                drop = len(self.buf) - BUFFER_BYTES
                del self.buf[:drop]
                self.base += drop
            self.last_output_at = now_iso()
            self.last_output_mono = time.monotonic()
            waiters = list(self.waiters)
        self._wake(waiters)

    def _wake(self, waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] | None = None) -> None:
        for loop, ev in waiters if waiters is not None else self._snapshot_waiters():
            with suppress(RuntimeError):  # döngü kapanmış (uygulama kapanırken)
                loop.call_soon_threadsafe(ev.set)

    def _snapshot_waiters(self) -> list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]:
        with self.lock:
            return list(self.waiters)

    def read_from(self, offset: int, limit: int = CHUNK_BYTES) -> tuple[bytes, int, int]:
        """(veri, verinin başladığı mutlak konum, sonraki konum). Konum tampondan eskiyse tamponun başına alınır."""
        with self.lock:
            start = min(max(offset, self.base), self.total)
            data = bytes(self.buf[start - self.base: start - self.base + limit])
            return data, start, start + len(data)

    def snapshot(self, now_mono: float | None = None) -> dict[str, Any]:
        now = time.monotonic() if now_mono is None else now_mono
        busy = self.state == "running" and self.last_output_mono > 0 and now - self.last_output_mono < 2.0
        return {
            "id": self.id, "tool": self.tool, "kind": self.kind, "label": self.label, "title": self.title,
            "cwd": self.cwd, "command": self.command, "project_id": self.project_id,
            "project_name": self.project_name, "created_at": self.created_at, "state": self.state,
            "exit_code": self.exit_code, "exited_at": self.exited_at, "cols": self.cols, "rows": self.rows,
            "last_output_at": self.last_output_at, "busy": busy, "bytes": self.total,
        }


class TerminalService:
    def __init__(self, svc: Services) -> None:
        self.svc = svc
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        from pcc.terminal.speech import Speech

        self.speech = Speech(svc)               # sesle yazma (yerel Whisper)

    # --- yardımcılar ----------------------------------------------------------------------------------
    def _desktop_only(self) -> None:
        if self.svc.cfg.server:
            raise TerminalError("Terminal yalnız masaüstü uygulamasında çalışır; sunucuda kabuk açılmaz")

    def _custom(self) -> dict[str, str]:
        raw = self.svc.settings.get(AGENTS_KEY)
        return dict(raw) if isinstance(raw, dict) else {}

    def _tool_specs(self) -> list[catalog.ToolSpec]:
        specs = list(catalog.AI_TOOLS) + catalog.shell_tools()
        for label, line in sorted(self._custom().items(), key=lambda kv: kv[0].lower()):
            parts = catalog.split_command_line(line)
            if parts:
                specs.append(catalog.ToolSpec(catalog.label_id(label), label, "custom", (parts[0],), tuple(parts[1:]),
                                              description=line))
        return specs

    def _resolve(self, spec: catalog.ToolSpec) -> str | None:
        for name in spec.commands:
            exe = catalog.resolve_exe(name, spec.extra_paths)
            if exe:
                return exe
        return None

    # --- katalog --------------------------------------------------------------------------------------
    def tools(self) -> dict[str, Any]:
        self._desktop_only()
        out, default_shell = [], None
        for spec in self._tool_specs():
            exe = self._resolve(spec)
            if spec.kind == "shell" and exe and default_shell is None:
                default_shell = spec.id
            out.append({"id": spec.id, "label": spec.label, "kind": spec.kind, "available": exe is not None,
                        "path": exe, "hint": spec.hint or None, "description": spec.description,
                        "removable": spec.kind == "custom"})
        return {"tools": out, "default_shell": default_shell}

    def add_agent(self, label: str, command: str) -> dict[str, Any]:
        self._desktop_only()
        label, command = label.strip(), command.strip()
        if not label or len(label) > 40 or any(c in label for c in '<>"\\/:|?*\n\r\t'):
            raise TerminalError("Ad 1–40 karakter olmalı ve \\ / : * ? \" < > | içermemeli")
        parts = catalog.split_command_line(command)
        if not parts:
            raise TerminalError("Komut boş olamaz")
        if len(command) > 400:
            raise TerminalError("Komut satırı en çok 400 karakter olabilir")
        if catalog.resolve_exe(parts[0]) is None:
            raise TerminalError(f"Komut bulunamadı: {parts[0]} (PATH'te yok; tam yolunu yazabilirsiniz)")
        agents = self._custom()
        if label not in agents and len(agents) >= 30:
            raise TerminalError("En çok 30 özel araç eklenebilir")
        agents[label] = command
        self.svc.settings.update({AGENTS_KEY: agents})
        self.svc.audit.record("terminal.agent_add", f"Terminal aracı eklendi: {label}", actor_type="user",
                              actor="kullanici", entity_type="terminal_agent", entity_id=label,
                              details={"komut": parts[0]}, risk="B")
        return self.tools()

    def remove_agent(self, label: str) -> dict[str, Any]:
        self._desktop_only()
        agents = self._custom()
        if label not in agents:
            raise TerminalError("Böyle bir özel araç yok")
        del agents[label]
        self.svc.settings.update({AGENTS_KEY: agents})
        self.svc.audit.record("terminal.agent_remove", f"Terminal aracı kaldırıldı: {label}", actor_type="user",
                              actor="kullanici", entity_type="terminal_agent", entity_id=label, risk="B")
        return self.tools()

    # --- oturum açma ----------------------------------------------------------------------------------
    def _cwd(self, project_id: int | None, cwd: str | None) -> tuple[str, str | None]:
        project_name: str | None = None
        if project_id is not None:
            row = self.svc.db.one("SELECT name FROM projects WHERE id=?", (project_id,))
            if row is None:
                raise TerminalError("Proje bulunamadı")
            project_name = row["name"]
        if cwd:
            path = Path(cwd)
            if not path.is_absolute() or not path.is_dir():
                raise TerminalError(f"Klasör bulunamadı: {cwd}")
            return str(path), project_name
        if project_id is not None:
            repo = self.svc.localrepo.repo_path(project_id)
            if repo is None or not repo.is_dir():
                raise TerminalError(f"{project_name} projesinin bu bilgisayarda klasörü yok; Projeler'den klasörünü "
                                    "bağlayın ya da bir klasör seçin")
            return str(repo), project_name
        return str(Path.home()), None

    def open(self, tool_id: str, *, project_id: int | None = None, cwd: str | None = None,
             title: str | None = None, cols: int = 120, rows: int = 30,
             extra_args: tuple[str, ...] = ()) -> dict[str, Any]:
        """`extra_args` yalnız çekirdek içinden verilir (kurulum yardımcısının kısa ilk iletisi); API almaz."""
        self._desktop_only()
        spec = next((s for s in self._tool_specs() if s.id == tool_id), None)
        if spec is None:
            raise TerminalError("Bilinmeyen terminal aracı")
        exe = self._resolve(spec)
        if exe is None:
            hint = f" Kurulum: {spec.hint}" if spec.hint else ""
            raise TerminalError(f"{spec.label} bu bilgisayarda bulunamadı.{hint}")
        folder, project_name = self._cwd(project_id, cwd)
        with self._lock:
            running = sum(1 for s in self._sessions.values() if s.state == "running")
            if running >= MAX_RUNNING:
                raise TerminalError(f"Aynı anda en çok {MAX_RUNNING} oturum açık olabilir; birini kapatın")
            if len(self._sessions) >= MAX_SESSIONS:
                raise TerminalError("Oturum listesi dolu; bitmiş oturumları kaldırın")
        argv = catalog.build_argv(exe, (*spec.args, *extra_args))
        try:
            pty = Pty(argv, cwd=folder, env=default_env(), cols=cols, rows=rows)
        except ConPtyError as exc:
            raise TerminalError(str(exc)) from exc
        name = (title or "").strip()[:MAX_TITLE] or spec.label
        session = Session(
            id=secrets.token_hex(6), tool=spec.id, kind=spec.kind, label=spec.label, title=name, cwd=folder,
            command=" ".join(argv), project_id=project_id, project_name=project_name, created_at=now_iso(),
            argv=argv, extra_args=extra_args, pty=pty, cols=cols, rows=rows)
        with self._lock:
            self._sessions[session.id] = session
        session.pump = threading.Thread(target=self._pump, args=(session,), name=f"terminal-{session.id}", daemon=True)
        session.pump.start()
        threading.Thread(target=self._watch, args=(session,), name=f"terminal-w-{session.id}", daemon=True).start()
        self.svc.audit.record(
            "terminal.open", f"Terminal oturumu açıldı: {spec.label}", actor_type="user", actor="kullanici",
            entity_type="terminal", entity_id=session.id, project_id=project_id,
            details={"arac": spec.id, "klasor": folder}, risk="B")
        self.svc.bus.publish("terminal.changed", {"id": session.id, "state": "running"})
        return session.snapshot()

    # --- süreç izleme ---------------------------------------------------------------------------------
    def _pump(self, s: Session) -> None:
        pty = s.pty
        assert pty is not None
        while True:
            try:
                chunk = pty.read()
            except Exception:
                break
            if not chunk:
                break
            s.append(chunk)

    def _watch(self, s: Session) -> None:
        pty = s.pty
        assert pty is not None
        pty.wait()
        s.exit_code = pty.exit_code()
        pty.close_console()  # okuma ucu kalan çıktıyı verip EOF alır
        if s.pump is not None:
            s.pump.join(5)
        try:
            pty.close()
        except Exception:
            log.exception("Terminal tutamakları kapatılamadı")
        killed = s.closing
        # Denetim kaydı durumdan ÖNCE yazılır: "bitti" gören kayda da bakabilmeli.
        self.svc.audit.record(
            "terminal.exit", f"Terminal oturumu bitti: {s.label}" + (" (kapatıldı)" if killed else ""),
            actor_type="user" if killed else "system", actor="kullanici" if killed else "pcc",
            entity_type="terminal", entity_id=s.id, project_id=s.project_id,
            details={"arac": s.tool, "cikis_kodu": s.exit_code}, risk="B")
        s.exited_at = now_iso()
        s.state = "exited"
        s._wake()
        if s.remove_on_exit:
            with self._lock:
                self._sessions.pop(s.id, None)
        self.svc.bus.publish("terminal.changed", {"id": s.id, "state": "removed" if s.remove_on_exit else "exited"})

    # --- okuma / yazma --------------------------------------------------------------------------------
    def _get(self, session_id: str) -> Session:
        s = self._sessions.get(session_id)
        if s is None:
            raise TerminalError("Oturum bulunamadı (kapanmış ya da DevKubbe yeniden başlamış olabilir)")
        return s

    def list(self) -> list[dict[str, Any]]:
        self._desktop_only()
        now = time.monotonic()
        with self._lock:
            items = sorted(self._sessions.values(), key=lambda s: s.created_at)
        return [s.snapshot(now) for s in items]

    def get(self, session_id: str) -> dict[str, Any]:
        self._desktop_only()
        return self._get(session_id).snapshot()

    def session(self, session_id: str) -> Session:
        self._desktop_only()
        return self._get(session_id)

    def send(self, session_id: str, data: str) -> None:
        self._desktop_only()
        s = self._get(session_id)
        raw = data.encode("utf-8", "replace")
        if len(raw) > MAX_INPUT_BYTES:
            raise TerminalError("Tek seferde en çok 256 KB yapıştırılabilir")
        if s.state != "running" or s.pty is None:
            raise TerminalError("Oturum bitmiş; yeniden başlatın")
        s.pty.write(raw)

    def resize(self, session_id: str, cols: int, rows: int) -> None:
        self._desktop_only()
        s = self._get(session_id)
        if s.state == "running" and s.pty is not None:
            s.pty.resize(cols, rows)
            s.cols, s.rows = cols, rows

    def rename(self, session_id: str, title: str) -> dict[str, Any]:
        self._desktop_only()
        s = self._get(session_id)
        name = title.strip()[:MAX_TITLE]
        if not name:
            raise TerminalError("Ad boş olamaz")
        s.title = name
        self.svc.bus.publish("terminal.changed", {"id": s.id, "state": s.state})
        return s.snapshot()

    def close(self, session_id: str, *, remove: bool = False) -> dict[str, Any]:
        """Çalışan oturumu sonlandırır (süreç ağacı dahil); `remove` ile bitince listeden de kalkar. Bitmiş oturum
        listeden kaldırılır."""
        self._desktop_only()
        s = self._get(session_id)
        if s.state == "running" and s.pty is not None:
            s.closing = True
            s.remove_on_exit = remove
            s.pty.terminate()
            return s.snapshot()
        with self._lock:
            self._sessions.pop(session_id, None)
        self.svc.bus.publish("terminal.changed", {"id": session_id, "state": "removed"})
        return s.snapshot()

    def restart(self, session_id: str) -> dict[str, Any]:
        """Bitmiş oturumu aynı araç, klasör ve adla yeniden başlatır (eski kayıt listeden kalkar)."""
        self._desktop_only()
        old = self._get(session_id)
        if old.state == "running":
            raise TerminalError("Oturum hâlâ çalışıyor")
        new = self.open(old.tool, project_id=old.project_id, cwd=old.cwd, title=old.title,
                        cols=old.cols, rows=old.rows, extra_args=old.extra_args)
        with self._lock:
            self._sessions.pop(session_id, None)
        self.svc.bus.publish("terminal.changed", {"id": session_id, "state": "removed"})
        return new

    # --- akış (SSE) -----------------------------------------------------------------------------------
    def subscribe(self, s: Session) -> asyncio.Event:
        ev = asyncio.Event()
        with s.lock:
            s.waiters.append((asyncio.get_running_loop(), ev))
        return ev

    def unsubscribe(self, s: Session, ev: asyncio.Event) -> None:
        with s.lock:
            s.waiters = [(lp, e) for lp, e in s.waiters if e is not ev]

    # --- kapanış --------------------------------------------------------------------------------------
    def shutdown(self) -> None:
        """Çekirdek durunca tüm oturumlar (alt süreçleriyle) sonlandırılır."""
        self.speech.shutdown()
        with self._lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            if s.state == "running" and s.pty is not None:
                s.closing = True
                threading.Thread(target=self._terminate, args=(s.pty,), name="pcc-terminal-end", daemon=True).start()
        deadline = time.monotonic() + 3
        for s in sessions:
            while s.state == "running" and time.monotonic() < deadline:
                time.sleep(0.05)

    @staticmethod
    def _terminate(pty: Pty) -> None:
        try:
            pty.terminate()
        except Exception:
            log.exception("Terminal oturumu sonlandırılamadı")

    def running_count(self) -> int:
        with self._lock:
            return sum(1 for s in self._sessions.values() if s.state == "running")

