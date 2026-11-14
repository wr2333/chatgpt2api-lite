// chatgpt2api-lite 原生 JS 基础（管理面仅做焦点处理，无敏感逻辑）。
// 只做两件事：标记 JS 可用、尊重 reduced-motion 的焦点行为。

(function () {
  "use strict";

  document.documentElement.classList.add("js-ready");

  var reduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  document.querySelectorAll("[data-focus-first]").forEach(function (container) {
    var field = container.querySelector("input, select, textarea");
    if (field) {
      field.focus({ preventScroll: reduced });
    }
  });
})();
