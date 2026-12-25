window.__ModuleLoader__.load({
  id: "dsh-plugin-georisk",
  factory: (require) => {
    var module = { exports: {} };
    var exports = module.exports;
    Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });

    const React = require("react");
    const jsxRuntime = require("react/jsx-runtime");
    const jsx = jsxRuntime.jsx;
    const jsxs = jsxRuntime.jsxs;

    const MAP_TAB_ID = "georisk-map";

    function GeoRiskBrandMark({ size = 22 }) {
      return jsx("svg", {
        width: size,
        height: size,
        viewBox: "0 0 28 28",
        fill: "none",
        xmlns: "http://www.w3.org/2000/svg",
        style: { display: "block", flexShrink: 0 },
        children: [
          jsx("rect", { key: "bg", width: 28, height: 28, rx: 7, fill: "#14635a" }),
          jsx("path", {
            key: "m1",
            d: "M5 20L11.2 10.5L15.6 16.5L18.4 13L23 20H5Z",
            fill: "#e3f1ee",
            fillOpacity: "0.95",
          }),
          jsx("circle", { key: "pt", cx: 19.5, cy: 8.5, r: 2.3, fill: "#f48c30" }),
        ],
      });
    }

    function GeoRiskBrandName() {
      return jsxs("span", {
        style: {
          fontWeight: 750,
          fontSize: "14.5px",
          letterSpacing: "-0.01em",
          color: "var(--fg-1, #1b2321)",
          display: "inline-flex",
          alignItems: "center",
          gap: "6px",
        },
        children: [
          jsx("span", { children: "GeoRisk-Agent" }),
          jsx("span", {
            style: {
              fontSize: "10.5px",
              fontWeight: 600,
              padding: "1px 6px",
              borderRadius: "999px",
              background: "#e3f1ee",
              color: "#14635a",
            },
            children: "v0.1",
          }),
        ],
      });
    }

    function GeoRiskMapIcon(props) {
      const sz = (props && props.size) || 20;
      return jsx("svg", {
        width: sz,
        height: sz,
        viewBox: "0 0 24 24",
        fill: "none",
        stroke: "currentColor",
        strokeWidth: "1.8",
        strokeLinecap: "round",
        strokeLinejoin: "round",
        children: [
          jsx("polygon", { key: "p", points: "3 6 9 3 15 6 21 3 21 18 15 21 9 18 3 21" }),
          jsx("line", { key: "l1", x1: "9", y1: "3", x2: "9", y2: "18" }),
          jsx("line", { key: "l2", x1: "15", y1: "6", x2: "15", y2: "21" }),
        ],
      });
    }

    function createMapBody(ctx) {
      return function GeoRiskMapBody() {
        const [fullscreen, setFullscreen] = React.useState(false);
        const [reloadKey, setReloadKey] = React.useState(0);

        const toggleFullscreen = () => {
          const next = !fullscreen;
          setFullscreen(next);
          if (ctx.layout && typeof ctx.layout.openRightbar === "function") {
            ctx.layout.openRightbar(true, next);
          }
        };

        return jsxs("div", {
          style: {
            display: "flex",
            flexDirection: "column",
            width: "100%",
            height: "100%",
            minHeight: "360px",
            background: "#f4f6f5",
          },
          children: [
            jsxs("div", {
              style: {
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: "8px",
                padding: "7px 12px",
                borderBottom: "1px solid var(--border-1, #e0ddd4)",
                background: "var(--bg-paper, #ffffff)",
                fontSize: "12.5px",
              },
              children: [
                jsxs("div", {
                  style: { display: "flex", alignItems: "center", gap: "8px", fontWeight: 600 },
                  children: [
                    jsx(GeoRiskBrandMark, { size: 18 }),
                    jsx("span", { children: "GeoRisk 空间地图面板" }),
                  ],
                }),
                jsxs("div", {
                  style: { display: "flex", alignItems: "center", gap: "6px" },
                  children: [
                    jsx("button", {
                      type: "button",
                      onClick: () => setReloadKey((k) => k + 1),
                      style: {
                        border: "1px solid #d4d0c5",
                        background: "#fff",
                        color: "#1b2321",
                        borderRadius: "6px",
                        padding: "3px 9px",
                        fontSize: "12px",
                        cursor: "pointer",
                      },
                      children: "刷新",
                    }),
                    jsx("button", {
                      type: "button",
                      onClick: toggleFullscreen,
                      style: {
                        border: "1px solid #14635a",
                        background: fullscreen ? "#14635a" : "#e3f1ee",
                        color: fullscreen ? "#fff" : "#14635a",
                        borderRadius: "6px",
                        padding: "3px 10px",
                        fontSize: "12px",
                        fontWeight: 600,
                        cursor: "pointer",
                      },
                      children: fullscreen ? "退出全屏" : "全屏展开",
                    }),
                    jsx("a", {
                      href: "/georisk/map",
                      target: "_blank",
                      rel: "noreferrer",
                      style: {
                        border: "1px solid #d4d0c5",
                        background: "#fff",
                        color: "#4d5955",
                        borderRadius: "6px",
                        padding: "3px 9px",
                        fontSize: "12px",
                        textDecoration: "none",
                      },
                      children: "新窗打开",
                    }),
                  ],
                }),
              ],
            }),
            jsx("iframe", {
              key: reloadKey,
              src: "/georisk/map",
              title: "GeoRisk-Agent GIS Map",
              style: {
                flex: 1,
                width: "100%",
                height: "100%",
                border: "0",
                display: "block",
              },
            }),
          ],
        });
      };
    }

    function GeoRiskMapTitle() {
      return jsx("span", { children: "GIS 空间地图" });
    }

    const inject = ["slots"];

    function apply(ctx) {
      // 1. Replace official DeepSeek Harness brand slots with GeoRisk-Agent branding
      ctx.slots.inject("sidebar.brand.mark", () =>
        ctx.slots.inject("sidebar.brand.name", function* () {
          yield ctx.slots.register({ name: "sidebar.brand.mark" }, GeoRiskBrandMark);
          yield ctx.slots.register({ name: "sidebar.brand.name" }, GeoRiskBrandName);
        })
      );

      // 2. Register GeoRisk GIS Map tab in right sidebar
      ctx.inject(["sidebarRightTabs", "sidebarRight"], (scope) => {
        scope.effect(
          () =>
            scope.sidebarRightTabs.register({
              id: MAP_TAB_ID,
              kind: MAP_TAB_ID,
              multiple: false,
              priority: "extension",
              title: () => "GIS 空间地图",
              keepMounted: true,
              guide: [
                {
                  id: "open",
                  order: 5,
                  title: () => "GIS 空间地图",
                  description: () => "图层叠加 · ROI 框选 · 滑坡复核",
                  icon: GeoRiskMapIcon,
                },
              ],
            }),
          "georisk.map.type"
        );

        const MapBody = createMapBody(scope);
        scope.effect(
          () =>
            scope.slots.inject("sidebar.right.pane.tab", () =>
              scope.slots.register(
                {
                  name: "sidebar.right.pane.tab",
                  key: MAP_TAB_ID,
                },
                MapBody
              )
            ),
          "georisk.map.body"
        );

        scope.effect(
          () =>
            scope.slots.inject("sidebar.right.pane.tab.title", () =>
              scope.slots.register(
                {
                  name: "sidebar.right.pane.tab.title",
                  key: MAP_TAB_ID,
                },
                GeoRiskMapTitle
              )
            ),
          "georisk.map.title"
        );
      });
    }

    exports.apply = apply;
    exports.inject = inject;
    return module.exports;
  },
});
