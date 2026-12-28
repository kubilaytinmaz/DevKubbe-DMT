// SPDX-License-Identifier: MIT
// Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
/**
 * Tek oturumun xterm.js ekranı. Sekme değişince bileşen kapanmaz (yalnız gizlenir): çıktı akmaya, kaydırma konumu
 * ve seçim korunmaya devam eder. Sayfadan çıkınca ekran yok olur ama oturum çekirdekte sürer; dönüşte çıktı geçmişi
 * baştan okunur (çekirdek son ~2 MB'ı tutar).
 */
import { FitAddon } from "@xterm/addon-fit";
import { SearchAddon } from "@xterm/addon-search";
import { Unicode11Addon } from "@xterm/addon-unicode11";
import { WebLinksAddon } from "@xterm/addon-web-links";
import { WebglAddon } from "@xterm/addon-webgl";
import { type ITheme, Terminal } from "@xterm/xterm";
import "@xterm/xterm/css/xterm.css";
import { forwardRef, useEffect, useImperativeHandle, useRef } from "react";
import type { CoreEndpoint } from "@/bridge/shell";
import { getBridge } from "@/bridge/shell";
import { createInputQueue, streamSession, terminalApi, windowsPty } from "./api";
import { TurnFx } from "./turnFx";

export type StreamState = "connecting" | "live" | "lost" | "gone";

export interface TerminalHandle {
  focus(): void;
  clear(): void;
  copy(): Promise<boolean>;
  paste(): Promise<void>;
  scrollToBottom(): void;
  find(query: string, direction: "next" | "prev"): boolean;
  clearFind(): void;
  hasSelection(): boolean;
  /** Metni yazma satırına yapıştırır (köşeli yapıştırma kipiyle; Enter gönderilmez). */
  insert(text: string): void;
}

interface Props {
  ep: CoreEndpoint;
  sessionId: string;
  active: boolean;
  fontSize: number;
  /** Oturum çalışıyor mu? Bitmiş oturuma tuş/yanıt dizisi gönderilmez. */
  running: boolean;
  /** Klavye odağı bu ekranda mı (bölünmüş görünümde iki ekran görünür, odak biridedir). */
  focused: boolean;
  /** Aracın vurgu rengi (#rrggbb): imleç ve seçim bu renkte olur. */
  accent?: string;
  /** Yapay zeka oturumu: mesaj gönderme / çalışma / sıra sizde görselleri açılır (Faz 84e). */
  fx?: boolean;
  /** false: çıktıdaki adresler tıklanır bağlantı olmaz (kurulum sohbeti). */
  links?: boolean;
  onPaletteKey: () => void;
  /** Oturum bittiyse çıktı tükenince `onExit` gelir; yazma yapılmaz. */
  onStream: (state: StreamState) => void;
  onExit: (code: number | null) => void;
  onSize: (cols: number, rows: number) => void;
  onSearchKey: () => void;
  onSearchResults: (current: number, total: number) => void;
  onError: (e: unknown) => void;
}

export const FONT_FAMILY = '"Cascadia Mono", "JetBrains Mono", "Fira Code", Consolas, "Courier New", monospace';

export const HUD_THEME: ITheme = {
  background: "#030a14",
  foreground: "#d6f3ff",
  cursor: "#19f0ff",
  cursorAccent: "#030a14",
  selectionBackground: "rgb(25 240 255 / 0.28)",
  selectionInactiveBackground: "rgb(25 240 255 / 0.14)",
  black: "#0a1626",
  red: "#ff5c7a",
  green: "#3dffc5",
  yellow: "#ffc23d",
  blue: "#5aa9ff",
  magenta: "#ff6bdd",
  cyan: "#19f0ff",
  white: "#cfefff",
  brightBlack: "#5d7a94",
  brightRed: "#ff8aa0",
  brightGreen: "#7dffd9",
  brightYellow: "#ffd97a",
  brightBlue: "#8cc4ff",
  brightMagenta: "#ff9be8",
  brightCyan: "#7df7ff",
  brightWhite: "#ffffff",
};

/** Temayı aracın rengine boyar; renk #rrggbb değilse HUD varsayılanı kalır. */
export function themeFor(accent?: string): ITheme {
  if (!accent || !/^#[0-9a-f]{6}$/i.test(accent)) return HUD_THEME;
  return {
    ...HUD_THEME,
    cursor: accent,
    selectionBackground: `${accent}47`,
    selectionInactiveBackground: `${accent}24`,
  };
}

export const TerminalView = forwardRef<TerminalHandle, Props>(function TerminalView(p, ref) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<HTMLDivElement>(null);
  const fx = useRef<TurnFx | null>(null);
  const term = useRef<Terminal | null>(null);
  const fit = useRef<FitAddon | null>(null);
  const search = useRef<SearchAddon | null>(null);
  const webgl = useRef<WebglAddon | null>(null);
  const cb = useRef(p);
  cb.current = p;

  useImperativeHandle(ref, () => ({
    focus: () => term.current?.focus(),
    clear: () => term.current?.clear(),
    copy: async () => {
      const text = term.current?.getSelection() ?? "";
      if (!text) return false;
      await navigator.clipboard.writeText(text);
      return true;
    },
    paste: async () => {
      const text = await navigator.clipboard.readText();
      if (text) term.current?.paste(text);
    },
    scrollToBottom: () => term.current?.scrollToBottom(),
    find: (query, direction) => {
      const s = search.current;
      if (!s || !query) return false;
      const opts = { incremental: false, decorations: { matchOverviewRuler: "#19f0ff", activeMatchColorOverviewRuler: "#ffc23d",
        matchBackground: "#1a5560", activeMatchBackground: "#7a5b10" } };
      return direction === "next" ? s.findNext(query, opts) : s.findPrevious(query, opts);
    },
    clearFind: () => search.current?.clearDecorations(),
    hasSelection: () => Boolean(term.current?.hasSelection()),
    insert: (text) => {
      term.current?.paste(text);
      term.current?.focus();
    },
  }), []);

  // Ekranı kur / yık (oturum başına bir kez).
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    const t = new Terminal({
      fontFamily: FONT_FAMILY,
      fontSize: cb.current.fontSize,
      lineHeight: 1.12,
      cursorBlink: true,
      cursorStyle: "bar",
      cursorWidth: 2,
      scrollback: 20_000,
      allowProposedApi: true,
      allowTransparency: false,
      smoothScrollDuration: 0,
      macOptionIsMeta: false,
      rightClickSelectsWord: true,
      theme: themeFor(cb.current.accent),
      windowsPty: windowsPty(navigator.userAgent),
      ...(cb.current.links === false ? { linkHandler: { activate: () => undefined } } : {}),
    });
    const fitAddon = new FitAddon();
    const searchAddon = new SearchAddon();
    t.loadAddon(fitAddon);
    t.loadAddon(searchAddon);
    t.loadAddon(new Unicode11Addon());
    t.unicode.activeVersion = "11";
    if (cb.current.links !== false) t.loadAddon(new WebLinksAddon((_e, uri) => void getBridge().then((b) => b.openUrl(uri))));
    t.open(el);
    term.current = t;
    fit.current = fitAddon;
    search.current = searchAddon;
    const resultsSub = searchAddon.onDidChangeResults((r) => cb.current.onSearchResults(r.resultIndex + 1, r.resultCount));

    const queue = createInputQueue(
      (data) => terminalApi.input(cb.current.ep, cb.current.sessionId, data),
      (e) => cb.current.onError(e),
    );
    const turn = cb.current.fx && view.current ? new TurnFx(view.current, cb.current.accent ?? "#19f0ff") : null;
    fx.current = turn;
    const dataSub = t.onData((d) => {
      if (!cb.current.running) return;
      queue.push(d);
      if (!turn) return;
      if (d === "\r") {
        // İletim dalgası imlecin ekrandaki yerinden çıkar (hücre boyu ekran ölçüsünden).
        const screen = el.querySelector(".xterm-screen")?.getBoundingClientRect();
        const box = view.current?.getBoundingClientRect();
        const b = t.buffer.active;
        if (screen && box && t.cols > 0 && t.rows > 0) {
          const x = screen.left - box.left + ((b.cursorX + 0.5) * screen.width) / t.cols;
          const y = screen.top - box.top + ((b.cursorY + 0.5) * screen.height) / t.rows;
          turn.send(Math.min(Math.max(x, 0), box.width), Math.min(Math.max(y, 0), box.height));
        } else {
          turn.send(0, box?.height ?? 0);
        }
      } else if (!d.startsWith("\x1b[200~")) {
        turn.typing();
      }
    });
    const binarySub = t.onBinary((d) => cb.current.running && queue.push(d));

    t.attachCustomKeyEventHandler((e) => {
      if (e.type !== "keydown") return true;
      const mod = e.ctrlKey || e.metaKey;
      if (mod && e.shiftKey && e.key.toLowerCase() === "p") {
        e.stopPropagation();
        cb.current.onPaletteKey();
        return false;
      }
      if (mod && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "f") {
        cb.current.onSearchKey();
        return false;
      }
      // Seçiliyken Ctrl+C kopyalar (seçim yoksa süreci keser, bkz. klasik kabuk davranışı); Ctrl+Shift+C her zaman kopyalar.
      if (mod && e.key.toLowerCase() === "c" && (e.shiftKey || t.hasSelection())) {
        const text = t.getSelection();
        if (text) void navigator.clipboard.writeText(text);
        return false;
      }
      if (mod && e.shiftKey && e.key.toLowerCase() === "v") {
        void navigator.clipboard.readText().then((text) => text && t.paste(text));
        return false;
      }
      return true;
    });

    // Boyut: kutu değişince sığdır; sığan boyut çekirdeğe (ConPTY) bildirilir.
    let resizeTimer: ReturnType<typeof setTimeout> | null = null;
    const sendSize = () => {
      resizeTimer = null;
      void terminalApi.resize(cb.current.ep, cb.current.sessionId, t.cols, t.rows).catch(() => undefined);
    };
    const sizeSub = t.onResize(({ cols, rows }) => {
      cb.current.onSize(cols, rows);
      if (resizeTimer) clearTimeout(resizeTimer);
      resizeTimer = setTimeout(sendSize, 90);
    });
    let raf = 0;
    const refit = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        // Gizli sekmede ölçü sıfırdır; sığdırma yapılmaz (boyut bozulmasın).
        if (el.offsetWidth > 20 && el.offsetHeight > 20) fitAddon.fit();
      });
    };
    const ro = new ResizeObserver(refit);
    ro.observe(el);
    refit();

    // Çıktı akışı.
    const ctrl = new AbortController();
    void streamSession(cb.current.ep, cb.current.sessionId, 0, {
      onChunk: (c) => {
        if (c.reset) t.reset();
        t.write(c.data);
        turn?.output(c.data.length);
      },
      onExit: (code) => cb.current.onExit(code),
      onState: (s) => cb.current.onStream(s),
    }, ctrl.signal);

    return () => {
      ctrl.abort();
      ro.disconnect();
      cancelAnimationFrame(raf);
      if (resizeTimer) clearTimeout(resizeTimer);
      queue.dispose();
      turn?.dispose();
      fx.current = null;
      dataSub.dispose();
      binarySub.dispose();
      sizeSub.dispose();
      resultsSub.dispose();
      webgl.current?.dispose();
      webgl.current = null;
      t.dispose();
      term.current = null;
      fit.current = null;
      search.current = null;
    };
  // Oturum kimliği/uç nokta değişirse ekran yeniden kurulur; diğer değerler cb üzerinden okunur.
  }, [p.sessionId, p.ep]);

  // Yazı boyutu.
  useEffect(() => {
    const t = term.current;
    if (!t) return;
    t.options.fontSize = p.fontSize;
    requestAnimationFrame(() => {
      if (host.current && host.current.offsetWidth > 20) fit.current?.fit();
    });
  }, [p.fontSize]);

  // Araç rengi (imleç + seçim).
  useEffect(() => {
    const t = term.current;
    if (t) t.options.theme = themeFor(p.accent);
    if (p.accent) fx.current?.setAccent(p.accent);
  }, [p.accent]);

  // Etkin sekme: sığdır, odakla, GPU çizimini yükle (en çok bir kaç bağlam; etkin olmayanda bırakılır).
  useEffect(() => {
    const t = term.current;
    if (!t) return;
    if (p.active) {
      requestAnimationFrame(() => {
        if (host.current && host.current.offsetWidth > 20) fit.current?.fit();
        if (cb.current.focused) t.focus();
      });
      if (!webgl.current) {
        try {
          const gl = new WebglAddon();
          gl.onContextLoss(() => {
            gl.dispose();
            if (webgl.current === gl) webgl.current = null;
          });
          t.loadAddon(gl);
          webgl.current = gl;
        } catch {
          webgl.current = null; // WebGL yoksa DOM çizimi sürer
        }
      }
    } else if (webgl.current) {
      webgl.current.dispose();
      webgl.current = null;
    }
  }, [p.active]);

  // Odak bu ekrana geçince klavye de buraya gelir.
  useEffect(() => {
    if (p.focused && p.active) term.current?.focus();
  }, [p.focused, p.active]);

  return (
    <div ref={view} className="trm-view" data-fx={p.fx ? "1" : "0"}>
      <div ref={host} className="trm-xterm" data-active={p.active ? "1" : "0"} />
      {p.fx && (
        <div className="trm-fx" aria-hidden>
          <i className="trm-fx-frame" />
          <i className="trm-fx-scan" />
          <i className="trm-fx-beam" />
          <i className="trm-fx-ripple" />
          <i className="trm-fx-ripple trm-fx-ripple-2" />
          <i className="trm-fx-done" />
          <i className="trm-fx-input" />
          <div className="trm-fx-hud hud-mono">
            <i className="trm-fx-dot" />
            <span className="trm-fx-label" />
            <span className="trm-fx-time" />
            <span className="trm-fx-size" />
            <canvas className="trm-fx-wave" />
          </div>
        </div>
      )}
    </div>
  );
});
