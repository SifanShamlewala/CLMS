/* Draws the dashboard charts. The data is in the page (json_script "vs-charts"); if Chart.js could not
   be loaded the canvases stay empty and the "Show the numbers" tables under each chart still work. */
(function () {
  var holder = document.getElementById("vs-charts");
  if (!holder || typeof Chart === "undefined") { return; }
  var palette = ["#17707a", "#e0a030", "#c0504d", "#6a8caf", "#7a9a3a", "#8e6bbf", "#d0743c", "#4a6572"];
  var charts = JSON.parse(holder.textContent);
  Chart.defaults.font.family = "'IBM Plex Sans', system-ui, sans-serif";
  charts.forEach(function (c) {
    var canvas = document.getElementById("chart-" + c.id);
    if (!canvas || !c.labels.length) { return; }
    var round = c.type === "doughnut" || c.type === "pie";
    var datasets = c.datasets.map(function (d, i) {
      var colour = palette[i % palette.length];
      return round
        ? { label: d.label, data: d.data, backgroundColor: c.labels.map(function (_, j) { return palette[j % palette.length]; }) }
        : { label: d.label, data: d.data, backgroundColor: colour, borderColor: colour, borderRadius: 3 };
    });
    new Chart(canvas, {
      type: c.type,
      data: { labels: c.labels, datasets: datasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: round || datasets.length > 1, position: "bottom" } },
        scales: round ? {} : {
          x: { stacked: c.stacked, ticks: { maxRotation: 45, autoSkip: true } },
          y: { stacked: c.stacked, beginAtZero: true, ticks: { precision: 0 } }
        }
      }
    });
  });
})();
