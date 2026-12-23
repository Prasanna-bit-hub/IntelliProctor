// "Points lost by event type" bars. The Chart.js instance is created once and then updated in
// place, so live events don't make it flicker or leak.
/* global Chart */
const css = (name) => getComputedStyle(document.body).getPropertyValue(name).trim();

const valueLabels = {
  id: "valueLabels",
  afterDatasetsDraw(chart) {
    const { ctx } = chart;
    ctx.save();
    ctx.fillStyle = css("--text");
    ctx.font = `500 12px ${css("--font-mono")}`;
    ctx.textBaseline = "middle";
    chart.getDatasetMeta(0).data.forEach((bar, i) => {
      ctx.fillText(String(chart.data.datasets[0].data[i]), bar.x + 6, bar.y);
    });
    ctx.restore();
  },
};

export function createBreakdown(canvas, box) {
  let chart = null;
  let rows = [];

  function build() {
    const font = { family: css("--font-sans"), size: 12 };
    return new Chart(canvas, {
      type: "bar",
      data: { labels: [], datasets: [{ data: [], backgroundColor: [], barThickness: 14,
        borderSkipped: "start", borderRadius: { topRight: 4, bottomRight: 4 } }] },
      options: {
        indexAxis: "y",
        maintainAspectRatio: false,
        animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : { duration: 300 },
        layout: { padding: { right: 36 } },
        scales: {
          x: { beginAtZero: true, border: { display: false }, grid: { color: css("--line") },
               ticks: { color: css("--text-muted"), font, maxTicksLimit: 5, precision: 0 } },
          y: { border: { color: css("--line-strong") }, grid: { display: false },
               ticks: { color: css("--text"), font, autoSkip: false } },
        },
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: css("--surface-2"), titleColor: css("--text"), bodyColor: css("--text"),
            borderColor: css("--line-strong"), borderWidth: 1, displayColors: false, padding: 10,
            titleFont: { ...font, weight: "600" }, bodyFont: font,
            callbacks: {
              title: ([item]) => `${item.raw} points`,
              label: (item) => {
                const r = rows[item.dataIndex];
                return [r.label, `${r.severity[0].toUpperCase()}${r.severity.slice(1)} severity, ${r.explanation.split(", ").slice(1).join(", ")}`];
              },
            },
          },
        },
      },
      plugins: [valueLabels],
    });
  }

  return {
    update(breakdown) {
      rows = breakdown;
      box.style.height = `${rows.length * 28 + 34}px`;
      chart ??= build();
      chart.data.labels = rows.map((r) => r.label);
      chart.data.datasets[0].data = rows.map((r) => r.penalty);
      // The severity marks: red pen, highlighter (outlined, it's too pale alone) and pencil.
      const fill = { high: css("--red-pen"), medium: css("--highlighter"), low: css("--pencil") };
      chart.data.datasets[0].backgroundColor = rows.map((r) => fill[r.severity]);
      chart.data.datasets[0].borderColor = rows.map((r) => (r.severity === "medium" ? css("--ink") : fill[r.severity]));
      chart.data.datasets[0].borderWidth = 1;
      chart.update();
    },
  };
}
