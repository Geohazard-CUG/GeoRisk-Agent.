import assert from "node:assert/strict";
import "../dsh-plugin-georisk/assets/vendor/georisk-iui.js";

const IUI = globalThis.GeoRiskIUI;

// 1. Safe Math Evaluator: Infinite-slope Factor of Safety
const fsVal = IUI.evalSafeExpr(
  "(c + gamma * z * pow(cos(rad(alpha)), 2) * tan(rad(phi))) / (gamma * z * sin(rad(alpha)) * cos(rad(alpha)))",
  { c: 12, gamma: 20, z: 3, alpha: 30, phi: 25 }
);
assert.ok(Number.isFinite(fsVal) && fsVal > 1.0 && fsVal < 1.5, `Unexpected Fs=${fsVal}`);

// 2. Rainfall I-D threshold: I = 14.82 * D^(-0.39)
const rainI = IUI.evalSafeExpr("14.82 * pow(D, -0.39)", { D: 24 });
assert.ok(Math.abs(rainI - 14.82 * Math.pow(24, -0.39)) < 1e-9);

// 3. Ternary + comparison + clamp
assert.equal(IUI.evalSafeExpr("slope > 25 && dist <= 500 ? 1 : 0", { slope: 28, dist: 300 }), 1);
assert.equal(IUI.evalSafeExpr("slope > 25 && dist <= 500 ? 1 : 0", { slope: 20, dist: 300 }), 0);
assert.equal(IUI.evalSafeExpr("clamp(x * 2, 0, 100)", { x: 80 }), 100);

// 4. Security sandbox: disallowed identifiers / functions must return NaN and never throw/execute
assert.ok(Number.isNaN(IUI.evalSafeExpr("constructor('return process')()", {})));
assert.ok(Number.isNaN(IUI.evalSafeExpr("process.exit(1)", {})));
assert.ok(Number.isNaN(IUI.evalSafeExpr("alert(1)", {})));
assert.ok(Number.isNaN(IUI.evalSafeExpr("__proto__", {})));

// 5. Streaming preprocessor: closed block + trailing unclosed block
const mdStreaming = [
  "分析结论如下：",
  "```georisk-ui",
  '{"type":"metrics","title":"核心指标","items":[{"label":"ROC-AUC","value":"0.912",}]}',
  "```",
  "下面给出参数试算：",
  "```georisk-ui",
  '{"type":"calculator","title":"边坡稳定性试算","inputs":[{"id":"alpha"',
].join("\n");

const p1 = IUI.preprocessMarkdown(mdStreaming, { streaming: true });
assert.equal(p1.slots.length, 2);
assert.equal(p1.slots[0].streaming, false);
assert.equal(p1.slots[0].spec.type, "metrics");
assert.equal(p1.slots[0].spec.items[0].value, "0.912");
assert.equal(p1.slots[1].streaming, true);
assert.equal(p1.slots[1].hint, "边坡稳定性试算");
assert.ok(!p1.markdown.includes('"inputs"'), "Raw partial JSON must not leak during streaming");

// 5b. Progressive streaming preview extracts partial metrics/slider labels
const mdProg = '```georisk-ui\n{"title":"易发性评估","subtitle":"5x5 CV","items":[{"label":"ROC-AUC","value":"0.914"},{"label":"高易发","value":34.2}';
const pProg = IUI.preprocessMarkdown(mdProg, { streaming: true });
assert.equal(pProg.slots.length, 1);
assert.equal(pProg.slots[0].subtitle, "5x5 CV");
assert.equal(pProg.slots[0].partialItems.length, 2);
assert.equal(pProg.slots[0].partialItems[0].label, "ROC-AUC");
assert.equal(pProg.slots[0].partialItems[0].value, "0.914");

// 6. Invalid closed JSON degrades gracefully
const p2 = IUI.preprocessMarkdown("正文\n```georisk-ui\n{not valid json\n```\n后续", { streaming: false });
assert.equal(p2.slots.length, 0);
assert.ok(p2.markdown.includes("正文") && p2.markdown.includes("后续"));

// 7. Client-side OLS regression helper
const ols = IUI.computeOls([
  { x: 10, y: 21 },
  { x: 20, y: 41 },
  { x: 30, y: 61 },
  { x: 40, y: 81 },
]);
assert.ok(ols && Math.abs(ols.slope - 2) < 1e-9 && Math.abs(ols.intercept - 1) < 1e-9 && Math.abs(ols.r2 - 1) < 1e-9);

// 8. Aggregation helper (count/sum/mean/median/min/max)
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "count"), 4);
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "sum"), 160);
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "mean"), 40);
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "median"), 25);
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "min"), 10);
assert.equal(IUI.aggNumbers([10, 20, 30, 100], "max"), 100);

// 9. Dashboard streaming skeleton hint + new analysis chart specs parse cleanly
const mdDashStream = '```georisk-ui\n{"type":"dashboard","rows":[{"township":"归州镇"';
const pDash = IUI.preprocessMarkdown(mdDashStream, { streaming: true });
assert.equal(pDash.slots.length, 1);
assert.equal(pDash.slots[0].hint, "多维联动看板");

const mdCharts = [
  '```georisk-ui',
  '{"type":"chart","chartType":"combo","title":"降雨与位移双轴","labels":["05-01","05-02"],"series":[{"name":"位移","data":[-2,-5]}],"secondarySeries":[{"name":"降雨","type":"bar","data":[12,85]}]}',
  '```',
  '```georisk-ui',
  '{"type":"chart","chartType":"heatmap","title":"相关性矩阵","labels":["坡度","速率"],"matrix":[[1,-0.92],[-0.92,1]]}',
  '```',
  '```georisk-ui',
  '{"type":"chart","chartType":"boxplot","title":"岩性形变分布","groups":[{"label":"泥岩","n":8,"min":-60,"q1":-50,"median":-42,"q3":-30,"max":-18,"mean":-41}]}',
  '```',
].join("\n");
const pCharts = IUI.preprocessMarkdown(mdCharts, { streaming: false });
assert.equal(pCharts.slots.length, 3);
assert.equal(pCharts.slots[0].spec.chartType, "combo");
assert.equal(pCharts.slots[1].spec.chartType, "heatmap");
assert.equal(pCharts.slots[2].spec.chartType, "boxplot");

console.log("ALL GEORISK-IUI TESTS PASSED (9/9)");
