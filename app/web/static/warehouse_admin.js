(function (global) {
  var fields = [];

  function esc(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function shell() {
    return global.WH_SHELL || {};
  }

  function fetchJson(url, options) {
    return shell().fetchJson(url, options);
  }

  function panelEl() {
    return shell().contentPanelEl;
  }

  function preparePanel(tab, item) {
    shell().contentTitleEl.textContent = item.title;
    shell().contentBreadcrumbEl.textContent = tab.title + " → " + item.title;
    shell().contentPlaceholderEl.hidden = true;
    panelEl().hidden = false;
    var card = document.querySelector(".wh-content-card");
    if (card) card.classList.add("wh-content-card--wide");
  }

  function isSecretKey(key) {
    return /(TOKEN|SECRET|PASSWORD|API_KEY|KEY|CLIENT_ID|CREDENTIALS)/i.test(String(key || ""));
  }

  function renderRows() {
    if (!fields.length) return '<p class="wh-msg">Переменные не найдены.</p>';
    var rows = fields
      .map(function (f, idx) {
        var secret = isSecretKey(f.key);
        return (
          '<tr data-index="' +
          idx +
          '">' +
          '<td><input type="text" class="wh-admin-env-key" value="' +
          esc(f.key) +
          '" /></td>' +
          '<td><input type="' +
          (secret ? "password" : "text") +
          '" class="wh-admin-env-value" value="' +
          esc(f.value) +
          '" autocomplete="off" /></td>' +
          '<td class="wh-admin-env-comment">' +
          esc(f.comment || "") +
          "</td>" +
          '<td><button type="button" class="wh-btn wh-btn-sm wh-admin-env-toggle">Показать</button> ' +
          '<button type="button" class="wh-btn wh-btn-sm wh-btn-danger wh-admin-env-remove">Удалить</button></td>' +
          "</tr>"
        );
      })
      .join("");
    return (
      '<table class="wh-employees-table wh-crm-table wh-admin-env-table">' +
      "<thead><tr><th>Переменная</th><th>Значение</th><th>Описание</th><th></th></tr></thead><tbody>" +
      rows +
      "</tbody></table>"
    );
  }

  function syncFromDom(root) {
    var next = [];
    root.querySelectorAll("tr[data-index]").forEach(function (tr) {
      var key = tr.querySelector(".wh-admin-env-key").value.trim();
      var value = tr.querySelector(".wh-admin-env-value").value;
      var comment = tr.querySelector(".wh-admin-env-comment").textContent || "";
      if (!key && !value) return;
      next.push({ key: key, value: value, comment: comment });
    });
    fields = next;
  }

  function refreshRows(root) {
    var box = root.querySelector("#whAdminEnvRows");
    box.innerHTML = renderRows();
    bindRowEvents(root);
  }

  function bindRowEvents(root) {
    root.querySelectorAll(".wh-admin-env-toggle").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var inp = btn.closest("tr").querySelector(".wh-admin-env-value");
        inp.type = inp.type === "password" ? "text" : "password";
        btn.textContent = inp.type === "password" ? "Показать" : "Скрыть";
      });
    });
    root.querySelectorAll(".wh-admin-env-remove").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (!confirm("Удалить переменную из .env?")) return;
        syncFromDom(root);
        var idx = parseInt(btn.closest("tr").getAttribute("data-index"), 10);
        fields.splice(idx, 1);
        refreshRows(root);
      });
    });
  }

  function saveEnv(root) {
    var msg = root.querySelector("#whAdminEnvMsg");
    msg.className = "wh-msg";
    msg.textContent = "Сохранение…";
    syncFromDom(root);
    fetchJson("/api/warehouse/admin/env", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fields: fields }),
    })
      .then(function (data) {
        fields = data.fields || fields;
        msg.className = "wh-msg wh-msg-ok";
        msg.textContent = "Сохранено. Перезапустите веб, API и run_sync.py, чтобы настройки применились полностью.";
        refreshRows(root);
      })
      .catch(function (err) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = err.message || "Ошибка сохранения";
      });
  }

  function methodClass(method) {
    var m = String(method || "").toUpperCase();
    if (m === "GET") return "wh-api-method--get";
    if (m === "POST") return "wh-api-method--post";
    if (m === "PUT") return "wh-api-method--put";
    if (m === "PATCH") return "wh-api-method--patch";
    if (m === "DELETE") return "wh-api-method--delete";
    return "";
  }

  function copyText(text) {
    var value = String(text || "");
    if (!value) return Promise.resolve();
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value);
    }
    return Promise.reject(new Error("Буфер обмена недоступен"));
  }

  function paramsHtml(row) {
    var params = row.params || [];
    if (!params.length && !row.body_example) return "";
    var bits = params.map(function (p) {
      return (
        "<code>" +
        esc(p.name) +
        "</code> <span class=\"wh-muted\">" +
        esc(p.in || "") +
        (p.required ? ", обязательный" : "") +
        "</span>"
      );
    });
    if (row.body_example) {
      bits.push("<code>body</code> <span class=\"wh-muted\">" + esc(row.body_example) + "</span>");
    }
    return '<div class="wh-api-params">' + bits.join(" · ") + "</div>";
  }

  function renderApiGroups(groups, query, authLabels) {
    var labels = authLabels || AUTH_LABELS;
    var q = String(query || "").trim().toLowerCase();
    var html = "";
    var shown = 0;
    groups.forEach(function (group, gi) {
      var items = (group.items || []).filter(function (row) {
        if (!q) return true;
        var hay = [
          row.method,
          row.path,
          row.summary,
          row.auth,
          group.title,
        ]
          .join(" ")
          .toLowerCase();
        return hay.indexOf(q) >= 0;
      });
      if (!items.length) return;
      shown += items.length;
      var open = gi < 8 || q;
      html +=
        "<details class=\"wh-api-group\"" +
        (open ? " open" : "") +
        "><summary><strong>" +
        esc(group.title) +
        "</strong> <span class=\"wh-muted\">" +
        items.length +
        "</span></summary><div class=\"wh-api-list\">" +
        items
          .map(function (row) {
            return (
              '<div class="wh-api-row">' +
              '<span class="wh-api-method ' +
              methodClass(row.method) +
              '">' +
              esc(row.method) +
              "</span>" +
              '<code class="wh-api-path">' +
              esc(row.path) +
              "</code>" +
              '<button type="button" class="wh-btn wh-btn-sm wh-api-copy" data-copy="' +
              esc(row.method + " " + row.path) +
              '">Копировать</button>' +
              '<div class="wh-api-summary">' +
              esc(row.summary || "") +
              "</div>" +
              '<div class="wh-muted">' +
              esc(labels[row.auth] || row.auth || "") +
              "</div>" +
              paramsHtml(row) +
              "</div>"
            );
          })
          .join("") +
        "</div></details>";
    });
    if (!html) {
      return '<p class="wh-msg">Ничего не найдено.</p>';
    }
    return (
      '<p class="wh-muted" id="whAdminApiCount">Показано методов: ' +
      shown +
      "</p>" +
      html
    );
  }

  var AUTH_LABELS = {
    none: "Без входа",
    session: "Cookie сессии API (после /api/v1/login)",
    session_or_bearer: "Cookie сессии API или Bearer WAREHOUSE_TASKS_API_TOKEN",
    warehouse_session: "Сессия панели /warehouse",
    legacy_session: "Сессия старой панели (/api/login)",
  };

  function bindApiCopy(root) {
    root.querySelectorAll(".wh-api-copy").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var msg = root.querySelector("#whAdminApiMsg");
        copyText(btn.getAttribute("data-copy") || "")
          .then(function () {
            msg.className = "wh-msg wh-msg-ok";
            msg.textContent = "Скопировано: " + (btn.getAttribute("data-copy") || "");
          })
          .catch(function (err) {
            msg.className = "wh-msg wh-msg-error";
            msg.textContent = err.message || "Не удалось скопировать";
          });
      });
    });
  }

  function renderApi(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-msg">Загрузка документации API…</p>';
    fetchJson("/api/warehouse/admin/api-docs")
      .then(function (data) {
        var groups = data.groups || [];
        var auth = data.auth || [];
        var examples = data.examples || [];
        var stats = data.stats || {};
        root.innerHTML =
          '<p class="wh-muted">Методы для связи с другими программами — процесс <code>warehouse-api</code> ' +
          "(<code>python run_api.py</code>), базовый URL <code>" +
          esc(data.desktop_base_url || "") +
          "</code>. Swagger того же процесса: <code>" +
          esc(data.desktop_docs_url || "") +
          "</code>. Ниже также перечислены методы браузерной панели.</p>" +
          '<p class="wh-msg" id="whAdminApiMsg"></p>' +
          '<div class="wh-api-auth">' +
          auth
            .map(function (block) {
              return (
                "<div><strong>" +
                esc(block.title) +
                "</strong><p class=\"wh-muted\">" +
                esc(block.detail) +
                "</p></div>"
              );
            })
            .join("") +
          "</div>" +
          '<div class="wh-api-examples">' +
          examples
            .map(function (ex) {
              return (
                "<div><strong>" +
                esc(ex.title) +
                "</strong><pre class=\"wh-api-curl\">" +
                esc(ex.curl) +
                "</pre></div>"
              );
            })
            .join("") +
          "</div>" +
          '<div class="wh-crm-toolbar">' +
          '<input type="search" id="whAdminApiSearch" class="wh-crm-search" placeholder="Поиск по методу, пути, описанию…" />' +
          '<span class="wh-muted">Всего: ' +
          esc(String(stats.total || 0)) +
          " (программ: " +
          esc(String(stats.desktop || 0)) +
          ", панель: " +
          esc(String(stats.web || 0)) +
          ")</span>" +
          "</div>" +
          '<div id="whAdminApiGroups">' +
          renderApiGroups(groups, "", data.auth_labels) +
          "</div>";
        var search = root.querySelector("#whAdminApiSearch");
        var box = root.querySelector("#whAdminApiGroups");
        search.addEventListener("input", function () {
          box.innerHTML = renderApiGroups(groups, search.value, data.auth_labels);
          bindApiCopy(root);
        });
        bindApiCopy(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function renderEnv(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-msg">Загрузка настроек…</p>';
    fetchJson("/api/warehouse/admin/env")
      .then(function (data) {
        fields = data.fields || [];
        root.innerHTML =
          '<div class="wh-crm-toolbar">' +
          '<button type="button" class="wh-btn" id="whAdminEnvAdd">+ Переменная</button>' +
          '<button type="button" class="wh-btn wh-btn-primary" id="whAdminEnvSave">Сохранить .env</button>' +
          "</div>" +
          '<p class="wh-msg" id="whAdminEnvMsg"></p>' +
          '<p class="wh-muted">Доступно только администраторам. Секреты скрыты в полях пароля, но сохраняются в обычный файл <code>.env</code>. ' +
          esc(data.restart_required_note || "После сохранения перезапустите сервис.") +
          "</p>" +
          '<div id="whAdminEnvRows">' +
          renderRows() +
          "</div>";
        bindRowEvents(root);
        root.querySelector("#whAdminEnvAdd").addEventListener("click", function () {
          syncFromDom(root);
          fields.push({ key: "", value: "", comment: "Новая переменная" });
          refreshRows(root);
        });
        root.querySelector("#whAdminEnvSave").addEventListener("click", function () {
          if (!confirm("Сохранить изменения в .env? Неверные значения могут остановить синк, веб или API после перезапуска.")) return;
          saveEnv(root);
        });
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function render(tab, item) {
    if (item.id === "env") {
      renderEnv(tab, item);
      return;
    }
    if (item.id === "api") {
      renderApi(tab, item);
      return;
    }
    preparePanel(tab, item);
    panelEl().innerHTML = '<p class="wh-msg">Раздел админ-панели пока не реализован.</p>';
  }

  global.WhAdmin = { render: render };
})(window);
