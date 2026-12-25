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

console.log("ALL GEORISK-IUI TESTS PASSED (6/6)");
