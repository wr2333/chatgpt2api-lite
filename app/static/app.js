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

// 文本导入标签切换（仅切换本地可见性，不提交/不请求）。
(function () {
  "use strict";

  document.querySelectorAll("[data-tabs]").forEach(function (tabs) {
    var buttons = tabs.querySelectorAll("[data-tab-target]");
    var panels = tabs.parentElement.querySelectorAll("[data-tab-panel]");
    buttons.forEach(function (button) {
      button.addEventListener("click", function () {
        var target = button.getAttribute("data-tab-target");
        buttons.forEach(function (item) {
          item.classList.toggle("is-active", item === button);
          item.setAttribute("aria-selected", item === button ? "true" : "false");
        });
        panels.forEach(function (panel) {
          panel.classList.toggle(
            "is-active",
            panel.getAttribute("data-tab-panel") === target
          );
        });
      });
    });
  });
})();

// 图片删除确认对话框。
(function () {
  "use strict";
  var dialog = document.getElementById("delete-dialog");
  var pending = null;
  document.querySelectorAll("form[data-confirm-delete]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.getAttribute("data-confirmed") === "1") return;
      event.preventDefault();
      if (!dialog || typeof dialog.showModal !== "function") {
        if (window.confirm(form.getAttribute("data-confirm-message") || "确定删除？")) {
          form.setAttribute("data-confirmed", "1");
          form.requestSubmit();
        }
        return;
      }
      pending = form;
      var message = dialog.querySelector("p");
      if (message) message.textContent = form.getAttribute("data-confirm-message") || "确定删除？";
      dialog.showModal();
    });
  });
  if (dialog) dialog.addEventListener("close", function () {
    if (dialog.returnValue === "confirm" && pending) {
      pending.setAttribute("data-confirmed", "1");
      pending.requestSubmit();
    }
    pending = null;
  });
})();

// 批量选择：提交批量表单前把勾选的账号 ID 注入为隐藏字段。
(function () {
  "use strict";

  var batchForms = document.querySelectorAll("form[data-batch-form]");
  if (batchForms.length) {
    batchForms.forEach(function (form) {
      form.addEventListener("submit", function () {
        var checked = Array.prototype.map.call(
          document.querySelectorAll("input.batch-select:checked"),
          function (input) {
            return input.value;
          }
        );
        form.querySelectorAll("input[name='selected']").forEach(function (input) {
          input.remove();
        });
        checked.forEach(function (value) {
          var input = document.createElement("input");
          input.type = "hidden";
          input.name = "selected";
          input.value = value;
          form.appendChild(input);
        });
      });
    });
  }

  // 下载选中最多 20 张；超过时前端先提示，避免提交后才返回错误。
  var zipForm = document.getElementById("batch-zip-form");
  if (zipForm) {
    zipForm.addEventListener("submit", function (event) {
      var count = document.querySelectorAll("input.batch-select:checked").length;
      if (count > 20) {
        event.preventDefault();
        window.alert("最多只能下载 20 张图片，请减少选择。");
      }
    });
  }

  // 批量刷新进度轮询（只显示计数，不包含账号/凭据）。
  var progress = document.getElementById("refresh-progress");
  var progressUrl = progress && progress.getAttribute("data-progress-url");
  if (progressUrl) {
    var poll = function () {
      fetch(progressUrl, {
        credentials: "same-origin",
        headers: { Accept: "application/json" }
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("progress");
          }
          return response.json();
        })
        .then(function (data) {
          if (data.running) {
            progress.textContent =
              "刷新中 " + data.done + "/" + data.total + "（失败 " + data.failed + "）";
            setTimeout(poll, 2000);
          } else if (data.done > 0) {
            progress.textContent =
              "刷新完成 " + data.done + "/" + data.total + "（失败 " + data.failed + "）";
          }
        })
        .catch(function () {});
    };
    poll();
  }
})();

// 远端来源导入进度轮询（只显示计数，不含账号/密钥）。
(function () {
  "use strict";

  var progress = document.getElementById("source-import-progress");
  var progressUrl = progress && progress.getAttribute("data-progress-url");
  if (!progressUrl) {
    return;
  }
  var poll = function () {
    fetch(progressUrl, {
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    })
      .then(function (response) {
        if (!response.ok) {
          throw new Error("progress");
        }
        return response.json();
      })
      .then(function (data) {
        if (data.running) {
          progress.textContent =
            "导入中 " + data.done + "/" + data.total + "（失败 " + data.failed + "）";
          setTimeout(poll, 2000);
        } else if (data.done > 0) {
          progress.textContent =
            "导入完成：新增 " +
            data.added +
            "，跳过 " +
            data.skipped +
            "，失败 " +
            data.failed +
            (data.error ? "（" + data.error + "）" : "");
        }
      })
      .catch(function () {});
  };
  poll();
})();
