import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import {
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  ToolboxComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";

echarts.use([
  BarChart,
  LineChart,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  ToolboxComponent,
  TooltipComponent,
  CanvasRenderer,
]);

const UsageChart = {
  init() {
    const chartsByContainer = new Map();

    const showChart = (container) => {
      if (!container.clientWidth || !container.clientHeight) return;
      const existingChart = chartsByContainer.get(container);
      if (existingChart) {
        existingChart.resize();
        return;
      }
      const dataEl = document.getElementById(container.dataset.chartDataId);
      if (!dataEl) return;
      const {
        labels,
        values,
        series: namedSeries,
        horizontal,
        chart_type: chartType = "bar",
        category_axis_label: categoryAxisLabel,
        value_axis_label: valueAxisLabel,
        secondary_value_axis_label: secondaryValueAxisLabel,
        value_format: valueFormat = "currency",
        data_zoom: dataZoom,
      } = JSON.parse(dataEl.textContent);
      const fitRows = container.hasAttribute("data-fit-rows");
      if (fitRows) {
        container.style.height = `${Math.max(400, labels.length * 30 + 120)}px`;
      }
      const isCount = valueFormat === "count";
      const countFormatter = new Intl.NumberFormat("en-GB", {
        maximumFractionDigits: 0,
      });
      const valueFormatter = (value) =>
        isCount ? countFormatter.format(value) : "$" + value.toFixed(2);
      const valueAxis = {
        type: "value",
        name: valueAxisLabel,
        nameLocation: "middle",
        minInterval: isCount ? 1 : undefined,
        axisLabel: {
          show: true,
          formatter: (value) =>
            isCount ? countFormatter.format(value) : `$${value}`,
        },
      };
      const multipleSeries = namedSeries?.length > 1;
      const dataZoomOptions = dataZoom
        ? [
            {
              type: "slider",
              show: true,
              xAxisIndex: 0,
              startValue: dataZoom.start,
              end: 100,
              height: 28,
              bottom: 10,
              handleSize: "100%",
              showDetail: true,
              backgroundColor: "#f3f2f1",
              fillerColor: "#d2e2f1",
              handleStyle: {
                color: "#1d70b8",
                borderColor: "#0b0c0c",
              },
            },
            {
              type: "inside",
              xAxisIndex: 0,
              startValue: dataZoom.start,
              end: 100,
              zoomOnMouseWheel: true,
              moveOnMouseMove: true,
            },
          ]
        : undefined;
      const seriesOptions = {
        series: (namedSeries ?? [{ values }]).map((series, index) => {
          const seriesType = horizontal ? "bar" : (series.type ?? chartType);
          const lineStyle = {
            ...(series.color ? { color: series.color } : {}),
            ...(series.line_style
              ? { type: series.line_style }
              : multipleSeries
                ? { type: index === 0 ? "solid" : "dashed" }
                : {}),
          };
          return {
            name: series.name,
            type: seriesType,
            yAxisIndex: series.y_axis_index ?? 0,
            data: series.values,
            smooth: !multipleSeries && seriesType === "line",
            areaStyle:
              !multipleSeries && !horizontal && seriesType === "line"
                ? {}
                : undefined,
            symbol: multipleSeries
              ? index === 0
                ? "circle"
                : "triangle"
              : undefined,
            itemStyle: series.color ? { color: series.color } : undefined,
            lineStyle: Object.keys(lineStyle).length ? lineStyle : undefined,
          };
        }),
        tooltip: { trigger: "axis", valueFormatter },
        ...(multipleSeries
          ? {
              legend: { top: 0, type: "scroll" },
            }
          : {}),
        ...(dataZoom
          ? {
              toolbox: {
                right: 0,
                feature: {
                  dataZoom: { yAxisIndex: "none" },
                  restore: {},
                },
              },
            }
          : {}),
        dataZoom: dataZoomOptions,
        color: multipleSeries ? ["#1d70b8", "#4b9b7d"] : ["#1d70b8"],
      };

      const chart = echarts.init(container);
      chart.setOption(
        horizontal
          ? {
              ...seriesOptions,
              grid: {
                containLabel: true,
                top: multipleSeries ? 45 : undefined,
                bottom: dataZoom ? 90 : multipleSeries ? 60 : undefined,
              },
              xAxis: {
                ...valueAxis,
                nameGap: 30,
              },
              yAxis: {
                type: "category",
                data: labels,
                ...(fitRows ? { axisLabel: { interval: 0 } } : {}),
                name: categoryAxisLabel,
                nameTextStyle: {
                  align: "left",
                  padding: [0, 0, 0, -80],
                },
              },
            }
          : {
              ...seriesOptions,
              grid:
                multipleSeries || dataZoom
                  ? {
                      containLabel: true,
                      top: 45,
                      left: 65,
                      right: secondaryValueAxisLabel ? 70 : 20,
                      bottom: dataZoom ? 90 : 60,
                    }
                  : undefined,
              xAxis: {
                type: "category",
                data: labels,
                name: categoryAxisLabel,
                nameLocation: "middle",
                nameGap: 30,
              },
              yAxis: secondaryValueAxisLabel
                ? [
                    { ...valueAxis, nameGap: 60 },
                    {
                      ...valueAxis,
                      name: secondaryValueAxisLabel,
                      nameGap: 60,
                    },
                  ]
                : {
                    ...valueAxis,
                    nameGap: multipleSeries ? 60 : 40,
                  },
            },
      );
      chartsByContainer.set(container, chart);
    };

    const resizeObserver = new ResizeObserver((entries) => {
      entries.forEach(({ target }) => showChart(target));
    });
    document.querySelectorAll("[data-chart-data-id]").forEach((container) => {
      resizeObserver.observe(container);
      showChart(container);
    });

    window.addEventListener("resize", () => {
      for (const container of chartsByContainer.keys()) {
        showChart(container);
      }
    });

    document.addEventListener("usage-chart:visible", (event) => {
      event.target
        .querySelectorAll("[data-chart-data-id]")
        .forEach((container) => {
          showChart(container);
        });
    });
  },
};

export default UsageChart;
