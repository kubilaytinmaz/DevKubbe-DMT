// SPDX-License-Identifier: MIT
// Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
/**
 * Terminal (masaüstü) — çekirdeğin `/api/terminal/*` uçlarının tipleri, sorguları ve canlı çıktı akışı.
 * Oturumlar yerel çekirdeğe bağlıdır; uzak sunucuya bağlıyken de terminal bu bilgisayarın çekirdeğiyle konuşur
 * (`useLocalCore`). Tarayıcıda/sunucu web arayüzünde terminal yoktur.
 */
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocalCore } from "@/api/core";
import { ApiError, apiAt, requestInit } from "@/api/client";
import type { IWindowsPty } from "@xterm/xterm";
import type { CoreEndpoint } from "@/bridge/shell";
import { tr } from "@/i18n/tr";

export type ToolKind = "ai" | "shell" | "custom";

export interface TerminalTool {
  id: string;
  label: string;
  kind: ToolKind;
  available: boolean;
  path: string | null;
  hint: string | null;
  description: string;
  removable: boolean;
}

export interface TerminalToolsResult {
  tools: TerminalTool[];
  default_shell: string | null;
}

export interface TerminalSession {
  id: string;
  tool: string;
  kind: ToolKind;
  label: string;
  title: string;
  cwd: string;
  command: string;
  project_id: number | null;
  project_name: string | null;
  created_at: string;
  state: "running" | "exited";
  exit_code: number | null;
  exited_at: string | null;
  cols: number;
  rows: number;
  last_output_at: string | null;
  busy: boolean;
  bytes: number;
}

export interface OpenArgs {
  tool: string;
  project_id?: number | null;
  cwd?: string | null;
  title?: string | null;
  cols?: number;
  rows?: number;
}

/** Terminal için kullanılacak uç nokta: yerel çekirdek (belirteçli). Yoksa (tarayıcı, sunucu web arayüzü) null. */
export function useTerminalEndpoint(): CoreEndpoint | null {
  const local = useLocalCore();
  return useMemo(() => (local && local.state === "ready" ? local.endpoint : null), [local]);
}

export function useTerminalTools(ep: CoreEndpoint | null) {
  return useQuery({
    queryKey: ["terminal", "tools"],
    queryFn: () => apiAt<TerminalToolsResult>(ep as CoreEndpoint, "/api/terminal/tools"),
    enabled: ep !== null,
    staleTime: 30_000,
  });
}

/** Oturum listesi: olay (`terminal.changed`) geldikçe ve çıktı hareketini (etkinlik grafiği) görmek için 1,2 sn'de bir yenilenir. */
export function useTerminalSessions(ep: CoreEndpoint | null) {
  return useQuery({
    queryKey: ["terminal", "sessions"],
    queryFn: async () => (await apiAt<{ sessions: TerminalSession[] }>(ep as CoreEndpoint, "/api/terminal/sessions")).sessions,
    enabled: ep !== null,
    refetchInterval: 1200,
    refetchIntervalInBackground: false,
  });
}

export const ACTIVITY_SAMPLES = 32;

export interface Activity {
  /** Oturum başına son örneklerin çıktı miktarı (bayt/örnek). */
  per: Record<string, number[]>;
  /** Tüm oturumların toplamı. */
  total: number[];
  /** Son örnekteki toplam çıktı hızı (bayt/sn). */
  rate: number;
}

/** Liste her yenilendiğinde (veri değişmese de) bir örnek alır: `bytes` farkı = o aralıktaki çıktı. Yalnız ölçülür. */
export function useActivity(list: TerminalSession[], updatedAt: number, intervalMs = 1200): Activity {
  const prev = useRef(new Map<string, number>());
  const [activity, setActivity] = useState<Activity>({ per: {}, total: [], rate: 0 });
  useEffect(() => {
    if (!updatedAt) return;
    let sum = 0;
    const deltas: Record<string, number> = {};
    for (const s of list) {
      const before = prev.current.get(s.id);
      deltas[s.id] = before === undefined ? 0 : Math.max(0, s.bytes - before);
      prev.current.set(s.id, s.bytes);
      sum += deltas[s.id] ?? 0;
    }
    for (const id of [...prev.current.keys()]) if (!(id in deltas)) prev.current.delete(id);
    setActivity((a) => {
      const per: Record<string, number[]> = {};
      for (const id of Object.keys(deltas)) per[id] = [...(a.per[id] ?? []).slice(-(ACTIVITY_SAMPLES - 1)), deltas[id] ?? 0];
      return { per, total: [...a.total.slice(-(ACTIVITY_SAMPLES - 1)), sum], rate: (sum * 1000) / intervalMs };
    });
  // Örnek yalnız yenileme zamanı değişince alınır (liste aynı kalsa da).
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [updatedAt]);
  return activity;
}

export const terminalApi = {
  open: (ep: CoreEndpoint, args: OpenArgs) =>
    apiAt<TerminalSession>(ep, "/api/terminal/sessions", { method: "POST", body: args }),
  input: (ep: CoreEndpoint, id: string, data: string) =>
    apiAt<{ ok: boolean }>(ep, `/api/terminal/sessions/${id}/input`, { method: "POST", body: { data } }),
  resize: (ep: CoreEndpoint, id: string, cols: number, rows: number) =>
    apiAt<{ ok: boolean }>(ep, `/api/terminal/sessions/${id}/resize`, { method: "POST", body: { cols, rows } }),
  rename: (ep: CoreEndpoint, id: string, title: string) =>
    apiAt<TerminalSession>(ep, `/api/terminal/sessions/${id}`, { method: "PATCH", body: { title } }),
  close: (ep: CoreEndpoint, id: string, remove = true) =>
    apiAt<TerminalSession>(ep, `/api/terminal/sessions/${id}?remove=${remove}`, { method: "DELETE" }),
  restart: (ep: CoreEndpoint, id: string) =>
    apiAt<TerminalSession>(ep, `/api/terminal/sessions/${id}/restart`, { method: "POST", body: {} }),
  addAgent: (ep: CoreEndpoint, label: string, command: string) =>
    apiAt<TerminalToolsResult>(ep, "/api/terminal/agents", { method: "POST", body: { label, command } }),
  removeAgent: (ep: CoreEndpoint, label: string) =>
    apiAt<TerminalToolsResult>(ep, `/api/terminal/agents/${encodeURIComponent(label)}`, { method: "DELETE" }),
  pickFolder: (ep: CoreEndpoint) => apiAt<{ path: string | null }>(ep, "/api/setup/pick-folder", { method: "POST", body: {} }),
  speechStatus: (ep: CoreEndpoint) => apiAt<SpeechStatus>(ep, "/api/terminal/speech"),
  speechInstall: (ep: CoreEndpoint, model = "turbo") =>
    apiAt<SpeechStatus>(ep, "/api/terminal/speech/install", { method: "POST", body: { confirm: true, model } }),
  /** Kayıt başlarken modeli belleğe aldırır (ilk çeviri beklemesin). */
  speechWarm: (ep: CoreEndpoint) => apiAt<{ warming: boolean }>(ep, "/api/terminal/speech/warm", { method: "POST", body: {} }),
  /** Ses (16 kHz tek kanal WAV) gövdede ham gönderilir; yalnız yerel çekirdeğe gider. */
  transcribe: async (ep: CoreEndpoint, wav: Blob, lang: string): Promise<TranscribeResult> => {
    const init = requestInit(ep, { method: "POST" });
    let res: Response;
    try {
      res = await fetch(`${ep.baseUrl}/api/terminal/speech/transcribe?lang=${encodeURIComponent(lang)}`, {
        ...init, headers: { ...(init.headers as Record<string, string>), "Content-Type": "audio/wav" }, body: wav,
      });
    } catch {
      throw new ApiError(0, tr.errors.network);
    }
    const data = (await res.json().catch(() => null)) as (TranscribeResult & { detail?: unknown }) | null;
    if (!res.ok) throw new ApiError(res.status, typeof data?.detail === "string" ? data.detail : tr.errors.generic);
    return data as TranscribeResult;
  },
};

export interface SpeechStatus {
  available: boolean;
  state: "missing" | "downloading" | "ready" | "error";
  model: string | null;
  target?: string;
  downloading?: boolean;
  models?: { id: string; installed: boolean; size_bytes: number }[];
  gpu?: { present: boolean; installed: boolean; active: boolean; failed: string | null; size_bytes: number };
  size_bytes: number;
  downloaded_bytes: number | null;
  error: string | null;
  loaded: boolean;
  languages: string[];
}

export interface TranscribeResult {
  text: string;
  language: string;
  seconds: number;
  elapsed_ms: number;
}

/** Sesle yazma durumu; model inerken ilerleme için saniyede bir sorulur. */
export function useSpeechStatus(ep: CoreEndpoint | null, enabled: boolean) {
  return useQuery({
    queryKey: ["terminal", "speech"],
    queryFn: () => terminalApi.speechStatus(ep as CoreEndpoint),
    enabled: ep !== null && enabled,
    refetchInterval: (q) => (q.state.data?.state === "downloading" ? 1000 : false),
  });
}

export function windowsPty(userAgent: string): IWindowsPty {
  return userAgent.includes("Windows") ? { backend: "conpty", buildNumber: 22621 } : {};
}

/** Tek tuş vuruşları küçük istek yağmuruna dönmesin ve sırası bozulmasın: kısa süre biriktirilir, tek tek (sıralı) gönderilir. */
export function createInputQueue(send: (data: string) => Promise<unknown>, onError: (e: unknown) => void, delayMs = 6) {
  let pending = "";
  let timer: ReturnType<typeof setTimeout> | null = null;
  let chain: Promise<unknown> = Promise.resolve();
  const flush = () => {
    timer = null;
    if (!pending) return;
    const data = pending;
    pending = "";
    chain = chain.then(() => send(data)).catch(onError);
  };
  return {
    push(data: string) {
      pending += data;
      timer ??= setTimeout(flush, delayMs);
    },
    flush,
    dispose() {
      if (timer) clearTimeout(timer);
      timer = null;
      pending = "";
    },
  };
}

export interface StreamChunk {
  /** Parçanın akıştaki mutlak konumu (bayt). */
  offset: number;
  data: Uint8Array;
  /** Tampon dönmüş: ekran temizlenip baştan yazılmalı. */
  reset: boolean;
}

export function decodeBase64(b64: string): Uint8Array {
  const bin = atob(b64);
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}

export interface StreamHandlers {
  onChunk: (c: StreamChunk) => void;
  onExit: (exitCode: number | null) => void;
  onState: (s: "connecting" | "live" | "lost" | "gone") => void;
}

/**
 * Oturum çıktısını okur (SSE). Kopunca kaldığı konumdan yeniden bağlanır; oturum yoksa (çekirdek yeniden başladı)
 * `gone` bildirir ve durur. Süreç bitip çıktı tükenince `onExit` çağrılır ve akış sonlanır.
 */
export async function streamSession(ep: CoreEndpoint, id: string, startOffset: number, h: StreamHandlers, signal: AbortSignal): Promise<void> {
  let offset = startOffset;
  let delay = 500;
  while (!signal.aborted) {
    h.onState("connecting");
    try {
      const res = await fetch(`${ep.baseUrl}/api/terminal/sessions/${id}/stream?offset=${offset}`, requestInit(ep, { signal, accept: "text/event-stream" }));
      if (res.status === 400 || res.status === 404) {
        h.onState("gone");
        return;
      }
      if (!res.ok || !res.body) throw new ApiError(res.status, tr.errors.network);
      h.onState("live");
      delay = 500;
      const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let idx: number;
        while ((idx = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, idx);
          buffer = buffer.slice(idx + 2);
          let event = "message";
          let dataLine = "";
          for (const line of block.split("\n")) {
            if (line.startsWith("event: ")) event = line.slice(7);
            else if (line.startsWith("data: ")) dataLine = line.slice(6);
          }
          if (!dataLine) continue;
          let payload: { o?: number; d?: string; r?: boolean; exit_code?: number | null };
          try {
            payload = JSON.parse(dataLine) as typeof payload;
          } catch {
            continue;
          }
          if (event === "exit") {
            h.onExit(payload.exit_code ?? null);
            return;
          }
          if (payload.d !== undefined && payload.o !== undefined) {
            const data = decodeBase64(payload.d);
            offset = payload.o + data.length;
            h.onChunk({ offset: payload.o, data, reset: Boolean(payload.r) });
          }
        }
      }
    } catch {
      if (signal.aborted) return;
    }
    if (signal.aborted) return;
    h.onState("lost");
    await new Promise((r) => setTimeout(r, delay));
    delay = Math.min(delay * 2, 8000);
  }
}
