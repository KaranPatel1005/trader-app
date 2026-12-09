"use client";

import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  type CandlestickData,
  type SeriesMarker,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { ApiError, savedDay } from "@/lib/api";

export const DAY_NOT_SAVED = "The day chart is saved after 15:45 IST on trading days.";

export type DayMarker = { kind: "entry" | "exit"; at: string; price: number };

// The chart draws UTC seconds; shifting by the IST offset makes its axis read in IST.
const IST_SECONDS = 19_800;
const chartTime = (ms: number) => (Math.floor(ms / 60_000) * 60 + IST_SECONDS) as UTCTimestamp;

/** The saved candles of one IST day, with entry/exit markers. */
export default function DayChart({
  symbol,
  day,
  markers,
}: {
  symbol: string;
  day: string;
  markers: DayMarker[];
}) {
  const host = useRef<HTMLDivElement>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const markerKey = JSON.stringify(markers);

  useEffect(() => {
    const el = host.current;
    if (!el) return;
    let disposed = false;
    setProblem(null);
    const chart = createChart(el, {
      autoSize: true,
      height: 300,
      layout: { attributionLogo: true },
      timeScale: { timeVisible: true, secondsVisible: false },
    });
    const series = chart.addSeries(CandlestickSeries);
    const wanted = JSON.parse(markerKey) as DayMarker[];
    savedDay(symbol, day).then(
      (list) => {
        if (disposed) return;
        const data: CandlestickData[] = list.map((c) => ({
          time: chartTime(Date.parse(c.t)),
          open: c.o,
          high: c.h,
          low: c.l,
          close: c.c,
        }));
        series.setData(data);
        const m: SeriesMarker<UTCTimestamp>[] = wanted
          .map((x) => ({
            time: chartTime(Date.parse(x.at)),
            position: x.kind === "entry" ? ("belowBar" as const) : ("aboveBar" as const),
            shape: x.kind === "entry" ? ("arrowUp" as const) : ("arrowDown" as const),
            color: x.kind === "entry" ? "#16a34a" : "#dc2626",
            text: `${x.kind === "entry" ? "Entry" : "Exit"} ${x.price.toFixed(2)}`,
          }))
          .sort((a, b) => (a.time as number) - (b.time as number));
        createSeriesMarkers(series, m);
        chart.timeScale().fitContent();
      },
      (e: unknown) => {
        if (disposed) return;
        setProblem(
          e instanceof ApiError && e.status === 404
            ? DAY_NOT_SAVED
            : e instanceof ApiError
              ? e.detail
              : "The day chart could not be loaded.",
        );
      },
    );
    return () => {
      disposed = true;
      chart.remove();
    };
  }, [symbol, day, markerKey]);

  return (
    <div>
      {problem && <p role="status">{problem}</p>}
      <div ref={host} style={{ width: "100%", height: 300, display: problem ? "none" : "block" }} />
      <p style={{ fontSize: "0.75rem", margin: "0.25rem 0" }}>
        Chart by{" "}
        <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">
          TradingView
        </a>
      </p>
    </div>
  );
}
