# SPDX-License-Identifier: MIT
# Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
"""Çekirdek giriş noktası: `python -m pcc`, paketlenmiş `pcc-core.exe` ya da konteynerde `pcc-core`.

Masaüstü kipi (varsayılan; Tauri kabuğu başlatır):
  El sıkışma: soket bağlandıktan sonra stdout'a TEK satır JSON yazılır:
    {"event":"ready","port":53817,"pid":1234,"version":"0.1.0","boot_id":"..."}
  Kabuk portu buradan okur; token ise ortam değişkeniyle (PCC_TOKEN) verilir, komut satırında görünmez.
Sunucu kipi (--mode server ya da PCC_MODE=server; konteyner):
  Ters vekil (TLS) arkasında 0.0.0.0:8080'de dinler; kullanıcı girişi + 2FA zorunludur; loglar konsola da yazılır.
  Ayarlar ortam değişkenlerinden okunur (bkz. pcc-core --help ve docs/self-hosting.md).
Çıkış kodu 75: yeniden başlatma isteği (ör. yedekten geri yükleme; konteynerde yeniden başlatma ilkesi uygular).
Yönetim komutları (secret-key, user, transfer) için: pcc/cli.py.
"""

from __future__ import annotations

import argparse
import json
import logging
import multiprocessing
import os
import secrets
import socket
import sys
import threading
import uuid
from pathlib import Path

from pcc import __version__, cli, jobobject, logsetup, watchdog
from pcc.backup import apply_pending_restore
from pcc.paths import AppPaths, default_root
from pcc.proclock import DataDirLock
from pcc.transfer import apply_pending_import, record_import, users_notice

log = logging.getLogger("pcc")

EXIT_RESTART = 75
EXIT_LOCKED = 3


def _bind(host: str, port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":
        # Başka bir sürecin aynı portu paylaşarak trafiği ele geçirmesini engeller.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # konteyner yeniden başlarken port beklemesin
    sock.bind((host, port))
    sock.listen(128)
    sock.set_inheritable(False)
    return sock


def _utf8_when_redirected() -> None:
    """Çıktı bir dosyaya/boruya yönlendirildiğinde Windows yerel kod sayfası (cp1254) yerine UTF-8 yazılır;
    yoksa Türkçe karakterler bozulur. Konsolda Python zaten Unicode yazar."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            reconfigure = getattr(stream, "reconfigure", None)
            if reconfigure:
                reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    _utf8_when_redirected()
    cli.set_language(cli.choose_language(sys.argv[1:] if argv is None else argv))
    parser = cli.build_parser()
    args = parser.parse_args(argv)
    if args.mode not in cli.MODES:
        parser.error(cli.t("geçersiz kip: {} (desktop ya da server)", args.mode))

    if args.rules_selftest:
        # Veri klasörüne dokunmaz: yalnızca paketlenmiş motorun (ayrıştırıcı, dedektörler, örnekler) sağlamlığı.
        from pcc.rules.selftest import run_suite

        result = run_suite()
        print(json.dumps({k: result[k] for k in ("engine_version", "total", "passed", "failed", "failures",
                                                 "duration_ms")}, ensure_ascii=False))
        return 0 if result["failed"] == 0 and result["total"] > 0 else 1

    if args.crawl_selftest:
        from pcc.crawl.selftest import run as crawl_selftest

        result = crawl_selftest()
        print(json.dumps(result, ensure_ascii=False))
        return 0 if not result["failed"] else 1

    if args.speech_selftest:
        from pcc.terminal.speech import selftest as speech_selftest

        result = speech_selftest()
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["ok"] else 1

    if args.command:
        return cli.run(args)
    return serve(args)


def serve(args: argparse.Namespace) -> int:
    server_mode = args.mode == "server"
    net: cli.ServerSettings | None = None
    if server_mode:
        try:
            net = cli.server_settings(args)
        except ValueError as exc:
            cli.print_error(exc)
            return 2
        host, port = net.host, net.port
    else:
        host, port = args.host or "127.0.0.1", args.port or 0
        if host not in ("127.0.0.1", "localhost"):
            print(cli.t("Masaüstü kipinde çekirdek yalnızca 127.0.0.1 üzerinde dinleyebilir"), file=sys.stderr)
            return 2

    paths = AppPaths(Path(args.data_dir) if args.data_dir else default_root())
    paths.ensure()
    logsetup.setup(paths.logs, dev=args.dev, console=server_mode)
    cli.translate_console_log()

    lock = DataDirLock(paths.core_lock)
    if not lock.acquire():
        print(cli.t("Bu veri klasörünü başka bir DevKubbe çekirdeği kullanıyor: {}", paths.root), file=sys.stderr)
        return EXIT_LOCKED
    if not server_mode:
        # Sesle yazma kütüphanesi kullanılıyorsa DLL'leri başka iş parçacığı yokken yükle (bkz. speech.preload).
        from pcc.terminal.speech import preload

        log = logging.getLogger("pcc")
        try:
            preload(paths.data)
        except Exception:
            log.exception("Sesle yazma kütüphanesi önceden yüklenemedi")
    try:
        return _serve_locked(args, paths, net, host, port)
    finally:
        lock.release()


def _serve_locked(args: argparse.Namespace, paths: AppPaths, net: cli.ServerSettings | None, host: str,
                  port: int) -> int:
    server_mode = net is not None
    if net is not None:
        from pcc import egress

        egress.enable(net.egress_allow)  # iç ağa giden bağlantılar engellenir (SSRF)
    # Sunucu kipinde yerel belirteç kullanılmaz (giriş oturumları var); yine de tahmin edilemez bir değer üretilir.
    supplied = os.environ.pop("PCC_TOKEN", "")
    token = (supplied if not server_mode else "") or secrets.token_urlsafe(32)
    logsetup.register_secret(token)

    restore = apply_pending_restore(paths)
    imported = apply_pending_import(paths)

    from pcc.app import create_app
    from pcc.crypto import CryptoError
    from pcc.services import RuntimeConfig, Services, StorageBusyError

    cfg = RuntimeConfig(boot_id=uuid.uuid4().hex[:12], token=token, dev=args.dev)
    if net is not None:
        cfg.mode = "server"
        cfg.public_url = net.public_url
        cfg.extra_origins = net.origins
        cfg.allowed_hosts = set(net.hosts)
        cfg.web_dir = net.web_dir
        cfg.browser_access = net.web_dir is not None
    try:
        if server_mode:
            cfg.secret_key = cli.server_key(paths)
        svc = Services(paths, cfg)
        applied = svc.init_storage()
    except CryptoError as exc:
        cli.print_error(exc)
        return 2
    except StorageBusyError as exc:
        cli.print_error(exc)
        return EXIT_LOCKED

    if restore is not None:
        ok = bool(restore.get("ok"))
        svc.audit.record("backup.restore.apply", "Yedekten geri yükleme uygulandı" if ok else
                         "Yedekten geri yükleme BAŞARISIZ", actor_type="system", risk="C",
                         result="ok" if ok else "error", details=restore)
        svc.notifications.create("backup.restore", "Yedekten geri yükleme tamamlandı" if ok else
                                 "Yedekten geri yükleme başarısız", severity="success" if ok else "error",
                                 body_tr=restore.get("error"))
    if imported is not None:
        record_import(svc, imported)
        imported_users = (imported.get("requested") or {}).get("users")
        if imported.get("ok") and imported_users:
            log.warning("%s", cli.message(users_notice(imported_users)))

    if args.print_openapi:
        print(json.dumps(create_app(svc, start_background=False).openapi(), ensure_ascii=False))
        return 0

    import uvicorn

    sock = _bind(host, port)
    cfg.port = sock.getsockname()[1]
    app = create_app(svc)
    options: dict = {"log_config": None, "access_log": False, "lifespan": "on", "timeout_graceful_shutdown": 5}
    if net is not None:
        # İstemci IP'si ve şema yalnızca güvenilen ters vekilin X-Forwarded-* başlıklarından alınır.
        # Boşta bağlantı süresi vekilinkinden (Traefik: 90 sn) uzun: uvicorn'un 5 sn'lik varsayılanında vekil, tam o
        # anda kapanan bağlantıyı yeniden kullanmaya çalışıp ara sıra 502 döndürebilir (bilinen yarış).
        options.update(proxy_headers=True, forwarded_allow_ips=net.forwarded_allow_ips, server_header=False,
                       timeout_keep_alive=120)
        if os.getpid() == 1:
            notice = cli.t("Çekirdek PID 1 olarak çalışıyor (init yok): sahipsiz alt süreçler zombi olarak birikir. "
                           "İmajı tini ile başlatın (Dockerfile ENTRYPOINT).")
            log.warning("%s", notice)
    server = uvicorn.Server(uvicorn.Config(app, **options))
    exit_code = {"code": 0}

    def request_exit(code: int) -> None:
        exit_code["code"] = code
        server.should_exit = True
        if net is None and sys.platform != "win32":
            threading.Thread(target=svc.terminal.shutdown, name="pcc-terminal-shutdown", daemon=True).start()

    svc.request_exit = request_exit
    if net is None:
        jobobject.attach_kill_on_close()
        watchdog.start_parent_watch(request_exit)
        watchdog.start_stdin_control(request_exit)
        handshake = {"event": "ready", "port": cfg.port, "pid": os.getpid(), "version": __version__,
                     "boot_id": cfg.boot_id, "migrations": applied}
        print(json.dumps(handshake), flush=True)
        log.info("Çekirdek hazır: 127.0.0.1:%s (açılış %s)", cfg.port, cfg.boot_id)
        if args.dev and not supplied:
            print(f"[dev] token: {token}", file=sys.stderr, flush=True)
    else:
        if not net.public_url:
            notice = cli.t("PCC_PUBLIC_URL tanımlı değil: sunucuya yalnızca localhost üzerinden erişilebilir")
            log.warning("%s", notice)
        notice = cli.t("DevKubbe sunucusu hazır: {} · genel adres: {} · web arayüzü: {} · sürüm {}",
                       f"{host}:{cfg.port}", net.public_url or "-", net.web_dir or cli.t("yok (yalnızca API)"),
                       __version__)
        log.info("%s", notice)
        if svc.auth.count_users() == 0:
            # Faz 93: ilk yönetici komut satırından açılır (web'de kimliksiz "ilk hesap" ekranı yok: saldırı yüzeyi).
            notice = cli.t("Henüz kullanıcı yok. İlk yöneticiyi oluşturun: "
                           "konteyner içinde pcc-core user add <ad> --role admin")
            log.warning("%s", notice)

    server.run(sockets=[sock])
    notice = cli.t("Çekirdek kapandı (çıkış kodu {})", exit_code["code"])
    log.info("%s", notice)
    return exit_code["code"]


if __name__ == "__main__":
    sys.exit(main())
