import { BarChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { SVGRenderer } from "echarts/renderers";
import { useEffect, useRef } from "react";

import type { Result } from "../lib/types";
import { chartOption, describe, markFor, type ChartContext, type Mark } from "./options";

echarts.use([BarChart, LineChart, ScatterChart, HeatmapChart, GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, VisualMapComponent, SVGRenderer]);

interface Props {
  chart: string;
  title: string;
  result: Result;
  context: ChartContext;
  onPick?: (mark: Mark) => void;
  height?: number;
}

export function Chart({ chart, title, result, context, onPick, height }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const instance = useRef<echarts.ECharts | null>(null);
  const pick = useRef(onPick);
  const shown = useRef({ result, chart });
  pick.current = onPick;
  shown.current = { result, chart };

  useEffect(() => {
    const made = echarts.init(box.current!, undefined, { renderer: "svg" });
    instance.current = made;
    made.on("click", (event) => {
      const mark = markFor(shown.current.result, event as never, shown.current.chart);
      if (mark) pick.current?.(mark);
    });
    const watcher = new ResizeObserver(() => made.resize());
    watcher.observe(box.current!);
    return () => {
      watcher.disconnect();
      made.dispose();
    };
  }, []);

  const selected = context.selected?.join("|");
  useEffect(() => {
    instance.current?.setOption(chartOption(chart, result, context), true);
    // `context` is rebuilt on every render, so its parts are compared instead.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart, result, context.currency, context.print, selected]);

  return <div ref={box} className={onPick ? "chart pickable" : "chart"} role="img" aria-label={describe(title, chart, result, context.currency)} style={height ? { height } : undefined} />;
}
