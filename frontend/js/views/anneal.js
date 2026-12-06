(function (global) {
  const { defineComponent, ref, onMounted, h } = Vue;

  const AnnealView = defineComponent({
    name: "AnnealView",
    setup() {
      const curves = ref([]);
      const runId = ref(1);
      const segForm = ref({
        segment_no: 1,
        hold_minutes: 30,
        setpoint_celsius: 500,
        cool_rate_c_per_min: 0.6,
        fan_feedback_ok: 1,
      });
      const msg = ref("");
      const err = ref("");

      async function refresh() {
        try {
          const res = await GlassApi.anneal.runCurves(runId.value);
          curves.value = res.items || [];
        } catch (e) {
          err.value = e.message;
        }
      }

      async function saveSeg() {
        err.value = "";
        try {
          await GlassApi.anneal.saveSegment(runId.value, segForm.value);
          msg.value = "已保存第 " + segForm.value.segment_no + " 段";
          await refresh();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function activate(segNo) {
        err.value = "";
        try {
          await GlassApi.anneal.activate(runId.value, segNo);
          msg.value = "已切换段控至 " + segNo;
          await refresh();
        } catch (e) {
          err.value = e.message;
        }
      }

      async function logToKiln(c) {
        err.value = "";
        try {
          const r = await GlassApi.anneal.kilnLog(c.id);
          msg.value = "第 " + c.segment_no + " 段已入正式窑志";
          await refresh();
        } catch (e) {
          err.value = e.message || "断点曲线不得记入正式窑志";
        }
      }

      onMounted(refresh);

      function statusBadge(c) {
        if (c.status_label === "断点" || c.segment_status === "broken") {
          return h("span", { class: "badge err" }, "断点");
        }
        if (c.segment_status === "logged" && !isGap(c)) return h("span", { class: "badge ok" }, "已入窑志");
        if (c.segment_status === "running") return h("span", { class: "badge warn" }, "运行中");
        if (c.segment_status === "armed") return h("span", { class: "badge" }, "待开段");
        return h("span", { class: "badge" }, c.status_label || c.segment_status);
      }

      function isGap(c) {
        return (
          c.broken_at_minute != null ||
          c.hold_minutes == null ||
          c.setpoint_celsius == null ||
          c.cool_rate_c_per_min == null
        );
      }

      function missingCells(c) {
        const miss = [];
        if (c.hold_minutes == null) miss.push("保温");
        if (c.setpoint_celsius == null) miss.push("设定温");
        if (c.cool_rate_c_per_min == null) miss.push("降温速率");
        return miss.length ? "缺 " + miss.join("、") : "—";
      }

      function fmt(v, unit) {
        return v == null ? "空" : v + " " + unit;
      }

      return function render() {
        return h("div", {}, [
          h("h2", { class: "page-title" }, "退火曲线"),
          err.value ? h("div", { class: "alert error" }, err.value) : null,
          msg.value ? h("div", { class: "alert ok" }, msg.value) : null,
          h("div", { class: "grid-2" }, [
            h("div", { class: "card" }, [
              h("h3", {}, "段参数录入"),
              h("label", {}, "机次 ID"),
              h("input", {
                type: "number",
                value: runId.value,
                onInput: function (e) {
                  runId.value = Number(e.target.value);
                },
              }),
              h("button", { class: "secondary", onClick: refresh }, "载入曲线"),
              h("label", {}, "段号"),
              h("input", {
                type: "number",
                value: segForm.value.segment_no,
                onInput: function (e) {
                  segForm.value.segment_no = Number(e.target.value);
                },
              }),
              h("label", {}, "保温分钟"),
              h("input", {
                type: "number",
                value: segForm.value.hold_minutes == null ? "" : segForm.value.hold_minutes,
                onInput: function (e) {
                  segForm.value.hold_minutes = e.target.value === "" ? null : Number(e.target.value);
                },
              }),
              h("label", {}, "设定温度 ℃"),
              h("input", {
                type: "number",
                value: segForm.value.setpoint_celsius == null ? "" : segForm.value.setpoint_celsius,
                onInput: function (e) {
                  segForm.value.setpoint_celsius = e.target.value === "" ? null : Number(e.target.value);
                },
              }),
              h("label", {}, "降温速率 ℃/min"),
              h("input", {
                type: "number",
                step: "0.1",
                value: segForm.value.cool_rate_c_per_min == null ? "" : segForm.value.cool_rate_c_per_min,
                onInput: function (e) {
                  // 空着就是空着：留空即断点，禁止用上一段速率补齐。
                  segForm.value.cool_rate_c_per_min = e.target.value === "" ? null : Number(e.target.value);
                },
              }),
              h("label", {}, "风机反馈正常"),
              h(
                "select",
                {
                  value: String(segForm.value.fan_feedback_ok),
                  onChange: function (e) {
                    segForm.value.fan_feedback_ok = Number(e.target.value);
                  },
                },
                [h("option", { value: "1" }, "正常"), h("option", { value: "0" }, "中断")]
              ),
              h("button", { onClick: saveSeg }, "保存段"),
            ]),
            h("div", { class: "card" }, [
              h("h3", {}, "曲线分段表"),
              h(
                "table",
                { class: "data" },
                h("thead", {}, [
                  h("tr", {}, [
                    h("th", {}, "段"),
                    h("th", {}, "保温"),
                    h("th", {}, "设定温"),
                    h("th", {}, "降温速率"),
                    h("th", {}, "断点"),
                    h("th", {}, "状态"),
                    h("th", {}, "操作"),
                  ]),
                ]),
                h(
                  "tbody",
                  {},
                  curves.value.map(function (c) {
                    const gap = isGap(c);
                    return h("tr", { key: c.id, class: gap ? "row-gap" : "" }, [
                      h("td", {}, c.segment_no),
                      h("td", {}, fmt(c.hold_minutes, "min")),
                      h("td", {}, fmt(c.setpoint_celsius, "℃")),
                      h("td", {}, fmt(c.cool_rate_c_per_min, "℃/min")),
                      h("td", {}, gap ? "断于 " + (c.broken_at_minute != null ? c.broken_at_minute : 28) + " 分 / " + missingCells(c) : "—"),
                      h("td", {}, statusBadge(c)),
                      h(
                        "td",
                        {},
                        h(
                          "button",
                          {
                            class: "secondary",
                            disabled: gap,
                            onClick: function () { activate(c.segment_no); },
                          },
                          gap ? "断点禁开" : "开下一段"
                        ),
                        h(
                          "button",
                          {
                            class: "secondary",
                            disabled: gap,
                            onClick: function () { logToKiln(c); },
                          },
                          gap ? "断点禁入志" : "记入窑志"
                        )
                      ),
                    ]);
                  })
                )
              ),
            ]),
          ]),
        ]);
      };
    },
  });

  global.GlassAnnealView = AnnealView;
})(window);