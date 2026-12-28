// SPDX-License-Identifier: MIT
// Copyright (c) 2025-2026 DMT (Dijitalde Müslümanlar Topluluğu) and DevKubbe contributors
/** Terminal: giriş kuyruğu (sıra + birleştirme), çıktı çözme ve araç görünüşü. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createInputQueue, decodeBase64, windowsPty } from "./api";
import { toolStyle } from "./toolStyle";

describe("giriş kuyruğu", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("kısa süredeki tuşları tek istekte, sırayla gönderir", async () => {
    const sent: string[] = [];
    const q = createInputQueue(async (d) => void sent.push(d), () => undefined, 6);
    q.push("a");
    q.push("b");
    q.push("\r");
    await vi.advanceTimersByTimeAsync(10);
    q.push("c");
    await vi.advanceTimersByTimeAsync(10);
    expect(sent).toEqual(["ab\r", "c"]);
  });

  it("bir istek yavaşsa sonrakini bekletir (sıra bozulmaz)", async () => {
    const order: string[] = [];
    let release: () => void = () => undefined;
    const q = createInputQueue(
      (d) => (d === "1" ? new Promise<void>((r) => { release = () => { order.push("1"); r(); }; }) : Promise.resolve(void order.push(d))),
      () => undefined,
      1,
    );
    q.push("1");
    await vi.advanceTimersByTimeAsync(5);
    q.push("2");
    await vi.advanceTimersByTimeAsync(5);
    expect(order).toEqual([]);
    release();
    await vi.advanceTimersByTimeAsync(5);
    expect(order).toEqual(["1", "2"]);
  });

  it("hata kuyruğu durdurmaz ve bildirilir; dispose bekleyeni atar", async () => {
    const errors: unknown[] = [];
    const sent: string[] = [];
    const q = createInputQueue(
      (d) => (d === "x" ? Promise.reject(new Error("kötü")) : Promise.resolve(void sent.push(d))),
      (e) => errors.push(e),
      1,
    );
    q.push("x");
    await vi.advanceTimersByTimeAsync(5);
    q.push("y");
    await vi.advanceTimersByTimeAsync(5);
    expect(errors).toHaveLength(1);
    expect(sent).toEqual(["y"]);
    q.push("z");
    q.dispose();
    await vi.advanceTimersByTimeAsync(10);
    expect(sent).toEqual(["y"]);
  });
});

describe("çıktı çözme ve araç görünüşü", () => {
  it("base64 baytlarını olduğu gibi çözer (UTF-8 bölünse de bozulmaz)", () => {
    const bytes = new TextEncoder().encode("ğüşiöç ✓");
    const b64 = btoa(String.fromCharCode(...bytes));
    expect([...decodeBase64(b64)]).toEqual([...bytes]);
  });

  it("bilinen araç sabit rozet alır, özel araç adından türetir", () => {
    expect(toolStyle("claude", "Claude Code", "ai").mono).toBe("CC");
    expect(toolStyle("ozel:Benim Araç", "Benim Araç", "custom").mono).toBe("BE");
    expect(toolStyle("ozel:?", "?", "custom").mono).toBe("AI");
  });
});

describe("yapay zeka turu (Faz 84e)", () => {
  it("Enter → iletildi → çıktı akarken yanıt akıyor → çıktı durunca sıra sizde → boşta", async () => {
    const { initialTurn, turnSend, turnOutput, turnTick, SENT_MS, QUIET_MS, WAIT_SHOW_MS } = await import("./turnFx");
    let s = turnOutput(initialTurn(), 500, 0);
    expect(s.bytes).toBe(0); // tur dışı çıktı sayılmaz
    s = turnSend(s, 1000);
    expect(turnTick(s, 1100).phase).toBe("sent");
    s = turnOutput(s, 300, 1200);
    s = turnTick(s, 1000 + SENT_MS + 1);
    expect(s.phase).toBe("working");
    s = turnOutput(s, 200, 2500);
    s = turnTick(s, 2500 + QUIET_MS - 1);
    expect(s.phase).toBe("working");
    s = turnTick(s, 2500 + QUIET_MS);
    expect(s.phase).toBe("waiting");
    expect(s.bytes).toBe(500);
    expect(s.doneMs).toBe(1500);
    expect(turnTick(s, 2500 + QUIET_MS + WAIT_SHOW_MS).phase).toBe("idle");
  });

  it("sürekli çıktı iletim dalgasını uzatmaz", async () => {
    const { initialTurn, turnSend, turnOutput, turnTick, SENT_MS } = await import("./turnFx");
    let s = turnSend(initialTurn(), 0);
    for (let at = 50; at < SENT_MS + 100; at += 50) s = turnOutput(s, 10, at);
    expect(turnTick(s, SENT_MS + 100).phase).toBe("working");
  });
});

describe("ConPTY ayarı", () => {
  it("yalnız Windows'ta verilir", () => {
    expect(windowsPty("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Edg/143.0")).toEqual({ backend: "conpty", buildNumber: 22621 });
    expect(windowsPty("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15")).toEqual({});
    expect(windowsPty("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15")).toEqual({});
  });
});
