(function (global) {
  const { defineComponent, ref, onMounted, h } = Vue;

  const DashboardView = defineComponent({
    name: "DashboardView",
    setup() {
      const data = ref(null);
      const err = ref("");

      onMounted(async function () {
        try {
          const base = await GlassApi.overview();
          const curves = await Promise.all(
            (base.runs || []).map(function (r) {
              return GlassApi.anneal.curveSummary(r.id).then(function (s) {
                return { run: r, curve: s };
              });
            })
          );
          base.curves = curves;
          data.value = base;
        } catch (e) {
          err.value = e.message;
        }
      });

      return function render() {
        const d = data.value;
        return h("div", {}, [
          h("h2", { class: "page-title" }, "总览看板"),
          err.value ? h("div", { class: "alert error" }, err.value) : null,
          !d
            ? h("p", {}, "正在汇总炉温、退火、测厚与出窑指标…")
            : h("div", { class: "grid-3" }, [
                group("炉温开次", [
                  ["在运机次", d.furnace.active_runs],
                  ["已结批", d.furnace.closed_runs],
                  ["未达线", d.furnace.below_line_runs],
                ]),
                group("退火曲线", [
                  ["运行段", d.anneal.running_segments],
                  ["断点段", d.anneal.broken_segments],
                  ["已入窑志", d.anneal.logged_segments],
                ]),
                group("测厚联检", [
                  ["待回样", d.gauges.pending_samples],
                  ["空读", d.gauges.bad_reads],
                  ["均值壁厚", d.gauges.avg_wall_mm || "—"],
                ]),
                group("出窑", [
                  ["在窑批", d.shipping.in_kiln_lots],
                  ["已盖章", d.shipping.stamped_lots],
                  ["窑位数", (d.shipping.slots || []).length],
                ]),
              ]),
          d && d.curves && d.curves.length
            ? h("div", { class: "card" }, [
                h("h3", {}, "机次曲线完整性"),
                h(
                  "table",
                  { class: "data" },
                  h("thead", {}, [
                    h("tr", {}, [
                      h("th", {}, "机次"),
                      h("th", {}, "曲线"),
                      h("th", {}, "完整段"),
                      h("th", {}, "断点段"),
                      h("th", {}, "窑志"),
                    ]),
                  ]),
                  h(
                    "tbody",
                    {},
                    d.curves.map(function (c) {
                      const run = c.run;
                      const curve = c.curve;
                      const gap = (curve.gap_segments || []).length > 0 || !curve.curve_complete;
                      return h("tr", { key: run.id, class: gap ? "row-gap" : "" }, [
                        h("td", {}, run.run_code),
                        h(
                          "td",
                          {},
                          curve.curve_complete
                            ? h("span", { class: "badge ok" }, "连续完整")
                            : h("span", { class: "badge err" }, "有断点")
                        ),
                        h("td", {}, curve.complete_segments + " / " + curve.segments.length),
                        h(
                          "td",
                          {},
                          (curve.gap_segments || []).length
                            ? curve.gap_segments
                                .map(function (g) {
                                  return "第" + g.segment_no + "段断于" + (g.broken_at_minute != null ? g.broken_at_minute : 28) + "分";
                                })
                                .join("；")
                            : "—"
                        ),
                        h(
                          "td",
                          {},
                          curve.kiln_log_ready
                            ? h("span", { class: "badge ok" }, "无断点入志")
                            : h("span", { class: "badge warn" }, "未完整入志")
                        ),
                      ]);
                    })
                  )
                ),
              ])
            : null,
        ]);
      };

      function group(title, pairs) {
        return h("div", { class: "card" }, [
          h("h3", {}, title),
          ...pairs.map(function (p) {
            return h("div", { style: "display:flex;justify-content:space-between;padding:0.35rem 0" }, [
              h("span", {}, p[0]),
              h("strong", {}, String(p[1])),
            ]);
          }),
        ]);
      }
    },
  });

  global.GlassDashboardView = DashboardView;
})(window);