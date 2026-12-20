(function () {
  "use strict";
  document.documentElement.classList.add("js-ready");
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  document.querySelectorAll("[data-focus-first]").forEach(function (container) { var field = container.querySelector("input, select, textarea"); if (field) field.focus({ preventScroll: reduced }); });

  // One reusable, accessible confirmation flow; loading handlers are registered afterwards.
  var confirmDialog = document.getElementById("confirm-dialog");
  var pendingForm = null;
  document.querySelectorAll("form[data-confirm-message], form[data-confirm-delete]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.confirmed === "1") { delete form.dataset.confirmed; return; }
      var message = form.getAttribute("data-confirm-message") || "确定删除？";
      event.preventDefault();
      if (!confirmDialog || typeof confirmDialog.showModal !== "function") {
        if (window.confirm(message)) { form.dataset.confirmed = "1"; form.requestSubmit(); }
        return;
      }
      pendingForm = form;
      var text = document.getElementById("confirm-dialog-message");
      if (text) text.textContent = message;
      confirmDialog.showModal();
    });
  });
  if (confirmDialog) confirmDialog.addEventListener("close", function () {
    var form = pendingForm; pendingForm = null;
    if (confirmDialog.returnValue === "confirm" && form) { form.dataset.confirmed = "1"; form.requestSubmit(); }
  });

  // Submit loading states occur only on the confirmed, actual submit.
  document.querySelectorAll("form[data-loading-text]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;
      var buttons = Array.prototype.slice.call(form.querySelectorAll("button[type=submit], input[type=submit]"));
      if (form.id) {
        buttons = buttons.concat(Array.prototype.slice.call(document.querySelectorAll('button[form="' + form.id + '"], input[form="' + form.id + '"]')));
      }
      var submitter = event.submitter;
      if (submitter && submitter.matches("button[data-loading-text], input[data-loading-text]") && buttons.indexOf(submitter) < 0) buttons.push(submitter);
      buttons.forEach(function (button) {
        if (!button.dataset.originalText) button.dataset.originalText = button.tagName === "INPUT" ? button.value : button.textContent;
        var label = button.getAttribute("data-loading-text") || form.getAttribute("data-loading-text");
        if (button.tagName === "INPUT") button.value = label; else button.textContent = label;
        button.disabled = true;
      });
    });
  });

  function checkboxesFor(table) { return Array.prototype.slice.call(table.querySelectorAll("input.batch-select")); }
  document.querySelectorAll("table").forEach(function (table) {
    var master = table.querySelector("input.batch-select-all");
    var boxes = checkboxesFor(table);
    var update = function () {
      var selected = boxes.filter(function (box) { return box.checked; }).length;
      if (master) { master.checked = boxes.length > 0 && selected === boxes.length; master.indeterminate = selected > 0 && selected < boxes.length; }
      document.querySelectorAll("[data-batch-btn]").forEach(function (button) {
        var base = button.dataset.baseLabel || button.textContent.trim(); button.dataset.baseLabel = base;
        button.disabled = selected === 0;
        button.textContent = selected ? base + " (" + selected + ")" : base;
      });
    };
    if (master) master.addEventListener("change", function () { boxes.forEach(function (box) { box.checked = master.checked; }); update(); });
    boxes.forEach(function (box) { box.addEventListener("change", update); }); update();
  });
  document.querySelectorAll("form[data-batch-form]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var checked = document.querySelectorAll("input.batch-select:checked");
      form.querySelectorAll("input[name='selected']").forEach(function (input) { input.remove(); });
      Array.prototype.forEach.call(checked, function (box) { var input = document.createElement("input"); input.type = "hidden"; input.name = "selected"; input.value = box.value; form.appendChild(input); });
      if (!checked.length && form.querySelector("[data-batch-btn]")) event.preventDefault();
    });
  });
  var zipForm = document.getElementById("batch-zip-form");
  if (zipForm) zipForm.addEventListener("submit", function (event) { if (document.querySelectorAll("input.batch-select:checked").length > 20) { event.preventDefault(); window.alert("最多只能下载 20 张图片，请减少选择。"); } });

  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      var value = button.getAttribute("data-copy") || "";
      function flash() { var original = button.dataset.copyLabel || button.textContent; button.dataset.copyLabel = original; button.textContent = "已复制 ✓"; window.setTimeout(function () { button.textContent = original; }, 1500); }
      function fallback() { var field = document.createElement("textarea"); field.value = value; field.setAttribute("readonly", ""); field.style.position = "fixed"; field.style.opacity = "0"; document.body.appendChild(field); field.select(); try { document.execCommand("copy"); } finally { field.remove(); } flash(); }
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(value).then(flash).catch(fallback); else fallback();
    });
  });

  document.querySelectorAll("[data-tabs]").forEach(function (tabs) {
    var buttons = Array.prototype.slice.call(tabs.querySelectorAll("[data-tab-target]"));
    var panels = Array.prototype.slice.call(tabs.parentElement.querySelectorAll("[data-tab-panel]"));
    var saved = null; try { saved = sessionStorage.getItem("import_active_tab"); } catch (_) {}
    function activate(target) {
      buttons.forEach(function (button) { var active = button.getAttribute("data-tab-target") === target; button.classList.toggle("is-active", active); button.setAttribute("aria-selected", active ? "true" : "false"); button.tabIndex = active ? 0 : -1; });
      panels.forEach(function (panel) { var active = panel.getAttribute("data-tab-panel") === target; panel.classList.toggle("is-active", active); panel.hidden = !active; });
      try { sessionStorage.setItem("import_active_tab", target); } catch (_) {}
    }
    buttons.forEach(function (button) { button.addEventListener("click", function () { activate(button.dataset.tabTarget); }); });
    if (buttons.some(function (button) { return button.dataset.tabTarget === saved; })) activate(saved);
    else { var initial = buttons.find(function (button) { return button.getAttribute("aria-selected") === "true"; }); if (initial) activate(initial.dataset.tabTarget); }
  });

  var precheck = document.getElementById("password-login-precheck");
  var passwordContent = document.getElementById("password_login_content");
  if (precheck && passwordContent) passwordContent.addEventListener("input", function () {
    var lines = passwordContent.value.split(/\r?\n/).map(function (line) { return line.trim(); }).filter(Boolean);
    var valid = 0; lines.forEach(function (line) { var parts = line.split("----"); if ((parts.length === 2 || parts.length === 3) && parts[0].indexOf("@") > 0 && parts[1].trim()) valid++; });
    precheck.textContent = lines.length + " 行 · " + valid + " 行格式有效" + (lines.length - valid ? " · " + (lines.length - valid) + " 行需检查" : "");
  });

  function pollProgress(element, label, reloadOnFinish) {
    if (!element) return; var url = element.getAttribute("data-progress-url"); if (!url) return;
    var wasRunning = false;
    function poll() { fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (response) { if (!response.ok) throw new Error("progress"); return response.json(); }).then(function (data) {
      if (data.running) { wasRunning = true; element.textContent = label + "中 " + data.done + "/" + data.total + "（失败 " + data.failed + "）"; window.setTimeout(poll, 2000); }
      else if (wasRunning) { element.textContent = label + "完成"; if (reloadOnFinish) window.setTimeout(function () { window.location.reload(); }, 800); }
      else if (data.done > 0) element.textContent = label + "完成 " + data.done + "/" + data.total + "（失败 " + data.failed + "）";
    }).catch(function () { element.textContent = "暂无法获取进度，稍后重试"; window.setTimeout(poll, 5000); }); }
    poll();
  }
  pollProgress(document.getElementById("refresh-progress"), "刷新", true);
  pollProgress(document.getElementById("source-import-progress"), "导入", true);

  var batch = document.getElementById("password-login-progress");
  if (batch && batch.dataset.running === "1") {
    var progressUrl = batch.dataset.progressUrl, summary = batch.querySelector(".password-progress__summary"), fill = batch.querySelector(".progress-bar__fill"), bar = batch.querySelector(".progress-bar"), failures = document.getElementById("password-login-failures");
    function pollBatch() { fetch(progressUrl, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (response) { if (!response.ok) throw new Error("progress"); return response.json(); }).then(function (data) {
      var total = Number(data.total) || 0, done = Number(data.done) || 0, percent = total ? Math.min(100, done / total * 100) : 0;
      fill.style.width = percent + "%"; bar.setAttribute("aria-valuemax", String(total)); bar.setAttribute("aria-valuenow", String(done));
      summary.textContent = data.running ? "登录导入中 " + done + "/" + total + " · 新增 " + data.created + " · 更新 " + data.updated + " · 失败 " + data.failed : "批量导入完成：新增 " + data.created + " 个，更新 " + data.updated + " 个，失败 " + data.failed + " 个。";
      if (Array.isArray(data.failures)) { failures.replaceChildren(); data.failures.forEach(function (failure) { var item = document.createElement("li"); item.textContent = "第 " + failure.line_no + " 行 · " + (failure.label || "") + "：" + (failure.reason || ""); failures.appendChild(item); }); }
      if (data.running) window.setTimeout(pollBatch, 1500); else { batch.dataset.running = "0"; window.setTimeout(function () { window.location.reload(); }, 800); }
    }).catch(function () { summary.textContent = "暂无法获取进度，稍后重试"; window.setTimeout(pollBatch, 5000); }); }
    pollBatch();
  }

  var lightbox = document.getElementById("lightbox-dialog");
  if (lightbox) {
    var items = [], sourceIndexes = Object.create(null);
    var triggers = Array.prototype.slice.call(document.querySelectorAll("[data-lightbox-trigger]"));
    triggers.forEach(function (trigger) {
      var src = trigger.getAttribute("data-lightbox-src");
      if (!Object.prototype.hasOwnProperty.call(sourceIndexes, src)) {
        sourceIndexes[src] = items.length;
        items.push({ src: src, url: trigger.dataset.lightboxUrl || "", meta: trigger.dataset.lightboxMeta || "", download: trigger.dataset.lightboxDownload || src });
      }
    });
    var image = lightbox.querySelector("[data-lightbox-image]"), meta = lightbox.querySelector("[data-lightbox-meta]"), download = lightbox.querySelector("[data-lightbox-download]"), copy = lightbox.querySelector("[data-lightbox-copy]"), index = 0;
    function showImage(next) { index = (next + items.length) % items.length; var item = items[index]; image.src = item.src; meta.textContent = item.meta; download.href = item.download; download.setAttribute("download", ""); copy.dataset.copy = item.url; }
    triggers.forEach(function (trigger) { trigger.addEventListener("click", function (event) { event.preventDefault(); showImage(sourceIndexes[trigger.getAttribute("data-lightbox-src")]); lightbox.showModal(); }); });
    lightbox.querySelector("[data-lightbox-close]").addEventListener("click", function () { lightbox.close(); });
    lightbox.querySelector("[data-lightbox-prev]").addEventListener("click", function () { showImage(index - 1); });
    lightbox.querySelector("[data-lightbox-next]").addEventListener("click", function () { showImage(index + 1); });
    lightbox.addEventListener("keydown", function (event) { if (event.key === "ArrowLeft") { event.preventDefault(); showImage(index - 1); } else if (event.key === "ArrowRight") { event.preventDefault(); showImage(index + 1); } });
    lightbox.addEventListener("click", function (event) { if (event.target === lightbox) lightbox.close(); });
  }
})();
