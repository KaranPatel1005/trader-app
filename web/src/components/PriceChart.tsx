"use client";

import {
  CandlestickSeries,
  createChart,
  type CandlestickData,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { candles as fetchCandles } from "@/lib/api";
import { usePlayground } from "@/lib/store";

// The chart draws UTC seconds; shifting by the IST offset makes its axis read in IST.
const IST_SECONDS = 19_800;

function chartTime(ms: number): UTCTimestamp {
  return (Math.floor(ms / 60_000) * 60 + IST_SECONDS) as UTCTimestamp;
}

export default function PriceChart({ symbol }: { symbol: string }) {
  const { prices } = usePlayground();
  const price = prices[symbol];
  const host = useRef<HTMLDivElement>(null);
  const series = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const bar = useRef<CandlestickData | null>(null);
  const loaded = useRef(false);
  const liveBar = useRef<CandlestickData | null>(null); // the current minute built from ticks

  // The chart itself: created here only (never during render), disposed on symbol change or unmount.
  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let disposed = false;
    const chart = createChart(el, {
      autoSize: true,
      height: 260,
      layout: { attributionLogo: true },
      timeScale: { timeVisible: true, secondsVisible: false },
    });
    const s = chart.addSeries(CandlestickSeries);
    series.current = s;
    bar.current = null;
    liveBar.current = null;
    loaded.current = false;
    fetchCandles(symbol).then(
      (list) => {
        if (disposed) return;
        const data: CandlestickData[] = list.map((c) => ({
          time: chartTime(Date.parse(c.t)),
          open: c.o,
          high: c.h,
          low: c.l,
          close: c.c,
        }));
        s.setData(data);
        loaded.current = true;
        bar.current = data.at(-1) ?? null;
        // A live tick that arrived before the history is put back in (merged into the same minute).
        const live = liveBar.current;
        const hist = bar.current;
        if (live && (!hist || (live.time as number) >= (hist.time as number))) {
          const merged: CandlestickData =
            hist && hist.time === live.time
              ? { ...hist, high: Math.max(hist.high, live.high), low: Math.min(hist.low, live.low), close: live.close }
              : live;
          bar.current = merged;
          liveBar.current = merged;
          s.update(merged);
        }
        chart.timeScale().fitContent();
      },
      () => undefined, // the offline banner reports it
    );
    return () => {
      disposed = true;
      series.current = null;
      bar.current = null;
      chart.remove();
    };
  }, [symbol]);

  // Live prices build the current minute's candle.
  const ltp = price?.ltp;
  const at = price?.at;
  useEffect(() => {
    const s = series.current;
    const last = loaded.current ? bar.current : liveBar.current;
    if (ltp === undefined) return;
    const time = chartTime(at ? Date.parse(at) : Date.now());
    let next: CandlestickData;
    if (last && last.time === time) {
      next = { ...last, high: Math.max(last.high, ltp), low: Math.min(last.low, ltp), close: ltp };
    } else if (!last || time > (last.time as number)) {
      next = { time, open: ltp, high: ltp, low: ltp, close: ltp };
    } else {
      return; // an older tick
    }
    liveBar.current = next;
    if (s && loaded.current) {
      bar.current = next;
      s.update(next);
    }
  }, [ltp, at]);

  return (
    <div>
      <div ref={host} style={{ width: "100%", height: 260 }} />
      <p style={{ fontSize: "0.75rem", margin: "0.25rem 0" }}>
        Chart by{" "}
        <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">
          TradingView
        </a>
      </p>
    </div>
  );
}
