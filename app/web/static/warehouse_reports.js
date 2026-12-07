(function (global) {
  var meta = { marketplaces: [], price_types: [] };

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

  function optionsHtml(items, valueKey, labelKey, selectedId) {
    return (items || [])
      .map(function (item) {
        var id = item[valueKey];
        var sel = String(selectedId || "") === String(id) ? " selected" : "";
        return '<option value="' + esc(id) + '"' + sel + ">" + esc(item[labelKey]) + "</option>";
      })
      .join("");
  }

  function downloadBlob(blob, filename) {
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () {
      URL.revokeObjectURL(url);
    }, 500);
  }

  function parseHeaderJson(name, headers) {
    var raw = headers.get(name);
    if (!raw) return null;
    try {
      return JSON.parse(raw);
    } catch (e) {
      return null;
    }
  }

  function formatMoney(value) {
    if (value == null || value === "") return "0";
    var n = Number(value);
    if (Number.isNaN(n)) return String(value);
    return n.toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function bindForm(root) {
    var form = root.querySelector("#whSalesAnalysisForm");
    var msg = root.querySelector("#whSalesAnalysisMsg");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      msg.className = "wh-msg";
      msg.textContent = "";
      var marketplace = root.querySelector("#whSalesMp").value;
      var priceTypeId = root.querySelector("#whSalesPriceType").value;
      if (!marketplace) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите маркетплейс.";
        return;
      }
      if (!priceTypeId) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите вид цен.";
        return;
      }
      var submitBtn = root.querySelector("#whSalesSubmit");
      submitBtn.disabled = true;
      msg.textContent = "Формируем отчёт…";
      var url =
        "/api/warehouse/reports/sales-analysis/export?marketplace=" +
        encodeURIComponent(marketplace) +
        "&price_type_id=" +
        encodeURIComponent(priceTypeId);
      fetch(url, { credentials: "include" })
        .then(function (r) {
          var stats = parseHeaderJson("X-Sales-Analysis-Stats", r.headers);
          if (!r.ok) {
            return r.text().then(function (text) {
              var detail = text || "HTTP " + r.status;
              try {
                var json = JSON.parse(text);
                if (json && json.detail) detail = json.detail;
              } catch (e2) {}
              throw new Error(typeof detail === "string" ? detail : "Не удалось сформировать отчёт");
            });
          }
          return r.blob().then(function (blob) {
            return { blob: blob, stats: stats };
          });
        })
        .then(function (result) {
          var stats = result.stats || {};
          var mp = String(stats.marketplace || marketplace).replace(/\s+/g, "_");
          var pt = String(stats.price_type || "prices").replace(/[^\w\-а-яА-ЯёЁ]+/gi, "_");
          downloadBlob(result.blob, "sales_analysis_" + mp + "_" + pt + ".xlsx");
          var extra = "";
          if (stats.missing_price_count) {
            extra =
              " Без цены в выбранном виде цен: " +
              stats.missing_price_count +
              " арт. (сумма по ним = 0).";
          }
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Готово. Позиций: " +
            (stats.rows || 0) +
            ", количество: " +
            (stats.quantity || 0) +
            ", сумма: " +
            formatMoney(stats.sum) +
            "." +
            extra +
            " Файл скачан.";
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function renderSalesAnalysis(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-placeholder">Загрузка...</p>';
    var fetchJson = shell().fetchJson;
    fetchJson("/api/warehouse/reports/sales-analysis/meta")
      .then(function (data) {
        meta = data || meta;
        root.innerHTML =
          '<div class="wh-route-card">' +
          '<p class="wh-muted">Отчёт по заказам выбранного маркетплейса: позиции суммируются по артикулу. ' +
          "Сумма считается по выбранному виду цен (количество × цена из каталога). Отменённые заказы не входят.</p>" +
          '<form id="whSalesAnalysisForm" class="wh-reports-form">' +
          '<label><span>Маркетплейс</span><select id="whSalesMp" required>' +
          '<option value="">— выберите —</option>' +
          optionsHtml(meta.marketplaces, "id", "title", "") +
          "</select></label>" +
          '<label><span>Вид цен</span><select id="whSalesPriceType" required>' +
          '<option value="">— выберите —</option>' +
          optionsHtml(meta.price_types, "id", "name", "") +
          "</select></label>" +
          '<div class="wh-tools-actions">' +
          '<button type="submit" class="wh-btn wh-btn-primary" id="whSalesSubmit">Сформировать Excel</button>' +
          "</div>" +
          "</form>" +
          '<p class="wh-msg" id="whSalesAnalysisMsg"></p>' +
          "</div>";
        bindForm(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function previousMonthValue() {
    var now = new Date();
    var d = new Date(now.getFullYear(), now.getMonth() - 1, 1);
    var m = String(d.getMonth() + 1);
    if (m.length < 2) m = "0" + m;
    return d.getFullYear() + "-" + m;
  }

  function bindWbAcquiring(root) {
    var form = root.querySelector("#whWbAcqForm");
    var msg = root.querySelector("#whWbAcqMsg");
    var submitBtn = root.querySelector("#whWbAcqSubmit");
    if (!form) return;
    var pollTimer = null;

    function stopPoll() {
      if (pollTimer) {
        clearTimeout(pollTimer);
        pollTimer = null;
      }
    }

    function setBusy(busy, text) {
      submitBtn.disabled = !!busy;
      form.querySelector("#whWbAcqMonth").disabled = !!busy;
      msg.className = busy ? "wh-msg" : msg.className;
      if (text) msg.textContent = text;
    }

    function pollJob(jobId) {
      shell()
        .fetchJson("/api/warehouse/reports/wb-acquiring/jobs/" + encodeURIComponent(jobId))
        .then(function (job) {
          if (job.status === "running") {
            setBusy(true, job.message || "Формируем отчёт…");
            pollTimer = setTimeout(function () {
              pollJob(jobId);
            }, 2000);
            return;
          }
          if (job.status === "error") {
            stopPoll();
            msg.className = "wh-msg wh-msg-error";
            msg.textContent = job.error || job.message || "Не удалось сформировать отчёт";
            setBusy(false);
            submitBtn.disabled = false;
            form.querySelector("#whWbAcqMonth").disabled = false;
            return;
          }
          return fetch(
            "/api/warehouse/reports/wb-acquiring/jobs/" + encodeURIComponent(jobId) + "/download",
            { credentials: "include" }
          ).then(function (r) {
            if (!r.ok) {
              return r.text().then(function (text) {
                throw new Error(text || "Не удалось скачать файл");
              });
            }
            return r.blob().then(function (blob) {
              downloadBlob(blob, job.filename || "wb_acquiring.xlsx");
              var stats = job.stats || {};
              stopPoll();
              msg.className = "wh-msg wh-msg-ok";
              msg.textContent =
                "Готово. Строк: " +
                (stats.rows || 0) +
                ", издержки (нетто): " +
                formatMoney(stats.net_fee) +
                ", НДС (нетто): " +
                formatMoney(stats.net_vat) +
                ". Файл скачан.";
              submitBtn.disabled = false;
              form.querySelector("#whWbAcqMonth").disabled = false;
            });
          });
        })
        .catch(function (err) {
          stopPoll();
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
          submitBtn.disabled = false;
          form.querySelector("#whWbAcqMonth").disabled = false;
        });
    }

    form.addEventListener("submit", function (e) {
      e.preventDefault();
      stopPoll();
      msg.className = "wh-msg";
      var month = root.querySelector("#whWbAcqMonth").value;
      if (!month) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите месяц.";
        return;
      }
      setBusy(true, "Запускаем выгрузку. У WB лимит 1 запрос в минуту — может занять несколько минут.");
      fetch("/api/warehouse/reports/wb-acquiring/generate", {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ month: month }),
      })
        .then(function (r) {
          return r.text().then(function (text) {
            var json = null;
            try {
              json = text ? JSON.parse(text) : null;
            } catch (e2) {
              json = null;
            }
            if (!r.ok) {
              var detail = (json && json.detail) || text || "HTTP " + r.status;
              throw new Error(typeof detail === "string" ? detail : "Не удалось запустить выгрузку");
            }
            return json;
          });
        })
        .then(function (data) {
          if (!data || !data.job_id) throw new Error("Нет идентификатора задания");
          pollJob(data.job_id);
        })
        .catch(function (err) {
          stopPoll();
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
          submitBtn.disabled = false;
          form.querySelector("#whWbAcqMonth").disabled = false;
        });
    });
  }

  function renderWbAcquiring(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-placeholder">Загрузка...</p>';
    shell()
      .fetchJson("/api/warehouse/reports/wb-acquiring/meta")
      .then(function (data) {
        if (!data || !data.configured) {
          root.innerHTML =
            '<div class="wh-route-card">' +
            '<p class="wh-msg wh-msg-error">Не задан WB_API_TOKEN. Для этого отчёта нужен токен WB с категорией «Финансы».</p>' +
            "</div>";
          return;
        }
        root.innerHTML =
          '<div class="wh-route-card">' +
          '<p class="wh-muted">Выгрузка отчёта Wildberries «Издержки на приём платежей» за календарный месяц. ' +
          "В Excel — сводка (нетто, продажи минус возвраты) и полная детализация, как в кабинете WB. " +
          "Запрос к WB ограничен: 1 раз в минуту, поэтому выгрузка может идти несколько минут.</p>" +
          '<form id="whWbAcqForm" class="wh-reports-form">' +
          '<label><span>Месяц</span><input type="month" id="whWbAcqMonth" required value="' +
          esc(previousMonthValue()) +
          '" /></label>' +
          '<div class="wh-tools-actions">' +
          '<button type="submit" class="wh-btn wh-btn-primary" id="whWbAcqSubmit">Сформировать Excel</button>' +
          "</div>" +
          "</form>" +
          '<p class="wh-msg" id="whWbAcqMsg"></p>' +
          "</div>";
        bindWbAcquiring(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function sourceOptionsHtml(sources, selectedId) {
    return (sources || [])
      .map(function (item) {
        var id = item.id;
        var sel = String(selectedId || "wb") === String(id) ? " selected" : "";
        var dis = item.implemented ? "" : " disabled";
        var label = item.title + (item.implemented ? "" : " (скоро)");
        return '<option value="' + esc(id) + '"' + sel + dis + ">" + esc(label) + "</option>";
      })
      .join("");
  }

  function stockCoverErrorText(text, status) {
    var detail = text || "HTTP " + status;
    try {
      var json = JSON.parse(text);
      if (json && json.detail) detail = json.detail;
    } catch (e2) {}
    return typeof detail === "string" ? detail : "Не удалось сформировать отчёт";
  }

  function stockCoverThumb(imageUrl) {
    var url = String(imageUrl || "").trim();
    if (!url) return '<td class="wh-cat-thumb-cell"></td>';
    return (
      '<td class="wh-cat-thumb-cell">' +
      '<img class="wh-cat-thumb" src="' + esc(url) + '" alt="" loading="lazy" ' +
      'onerror="this.remove()" /></td>'
    );
  }

  function stockCoverDays(days) {
    if (days === null || days === undefined || days === "") return "∞";
    return String(days);
  }

  function renderStockCoverTable(rows) {
    var body = (rows || [])
      .map(function (row) {
        return (
          "<tr>" +
          stockCoverThumb(row.image_url) +
          "<td>" + esc(row.sku) + "</td>" +
          "<td>" + esc(row.name) + "</td>" +
          '<td class="wh-num">' + esc(String(row.quantity == null ? 0 : row.quantity)) + "</td>" +
          '<td class="wh-num">' + esc(String(row.demand == null ? 0 : row.demand)) + "</td>" +
          '<td class="wh-num">' + esc(stockCoverDays(row.days)) + "</td>" +
          "</tr>"
        );
      })
      .join("");
    if (!body) {
      return '<p class="wh-muted">Нет товаров.</p>';
    }
    return (
      '<div class="wh-order-table-wrap">' +
      '<table class="wh-employees-table"><thead><tr>' +
      "<th></th><th>Артикул</th><th>Название</th><th>Количество</th><th>Потребность</th><th>Хватит, дней</th>" +
      "</tr></thead><tbody>" + body + "</tbody></table></div>"
    );
  }

  function bindStockByWarehouse(root) {
    var form = root.querySelector("#whStockWhForm");
    var msg = root.querySelector("#whStockWhMsg");
    var view = root.querySelector("#whStockWhView");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      msg.className = "wh-msg";
      msg.textContent = "";
      if (view) view.innerHTML = "";
      var source = root.querySelector("#whStockWhSource").value;
      var format = root.querySelector("#whStockWhFormat").value;
      if (!source) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите маркетплейс.";
        return;
      }
      var submitBtn = root.querySelector("#whStockWhSubmit");
      submitBtn.disabled = true;
      msg.textContent =
        "Запрашиваем остатки и продажи WB за 30 дней. Обычно это занимает несколько минут.";
      var query = "source=" + encodeURIComponent(source);
      if (format === "excel") {
        fetch("/api/warehouse/reports/stock-by-warehouse/export?" + query, { credentials: "include" })
          .then(function (r) {
            var stats = parseHeaderJson("X-Stock-By-Warehouse-Stats", r.headers);
            if (!r.ok) {
              return r.text().then(function (text) {
                throw new Error(stockCoverErrorText(text, r.status));
              });
            }
            return r.blob().then(function (blob) {
              return { blob: blob, stats: stats };
            });
          })
          .then(function (result) {
            var stats = result.stats || {};
            downloadBlob(result.blob, stats.filename || "ostatki_sklady_wb.xlsx");
            msg.className = "wh-msg wh-msg-ok";
            msg.textContent =
              "Готово. Позиций: " +
              (stats.rows || 0) +
              ", количество: " +
              (stats.quantity || 0) +
              ". Файл скачан.";
          })
          .catch(function (err) {
            msg.className = "wh-msg wh-msg-error";
            msg.textContent = err.message || String(err);
          })
          .finally(function () {
            submitBtn.disabled = false;
          });
        return;
      }
      shell()
        .fetchJson("/api/warehouse/reports/stock-by-warehouse/data?" + query)
        .then(function (data) {
          var rows = (data && data.rows) || [];
          if (view) view.innerHTML = renderStockCoverTable(rows);
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Позиций: " +
            rows.length +
            ". Продажи " +
            ((data && data.date_from) || "") +
            " — " +
            ((data && data.date_to) || "") +
            ".";
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function renderStockByWarehouse(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-placeholder">Загрузка...</p>';
    shell()
      .fetchJson("/api/warehouse/reports/stock-by-warehouse/meta")
      .then(function (data) {
        var sources = (data && data.sources) || [];
        if (data && data.wb_configured === false) {
          root.innerHTML =
            '<div class="wh-route-card">' +
            '<p class="wh-msg wh-msg-error">Не задан WB_API_TOKEN. Для складов WB нужен токен с категорией «Аналитика».</p>' +
            "</div>";
          return;
        }
        root.innerHTML =
          '<div class="wh-route-card">' +
          '<p class="wh-muted">Срок, на который хватит остатка, и потребность. Количество — сумма округов «Склад WB РФ». ' +
          "Потребность = продажи за 60 дней минус количество: столько товара нужно. " +
          "Дней = количество × 30 / продажи за 30 дней. Если продаж нет, в колонке «∞». " +
          "Товары без остатка тоже в списке. Сейчас работает только Wildberries.</p>" +
          '<form id="whStockWhForm" class="wh-reports-form">' +
          '<label><span>Маркетплейс</span><select id="whStockWhSource" required>' +
          sourceOptionsHtml(sources, "wb") +
          "</select></label>" +
          '<label><span>Формат</span><select id="whStockWhFormat" required>' +
          '<option value="web" selected>Просмотр в браузере</option>' +
          '<option value="excel">Excel</option>' +
          "</select></label>" +
          '<div class="wh-tools-actions">' +
          '<button type="submit" class="wh-btn wh-btn-primary" id="whStockWhSubmit">Сформировать</button>' +
          "</div>" +
          "</form>" +
          '<p class="wh-msg" id="whStockWhMsg"></p>' +
          '<div id="whStockWhView"></div>' +
          "</div>";
        bindStockByWarehouse(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function bindProductDemand(root) {
    var form = root.querySelector("#whDemandForm");
    var msg = root.querySelector("#whDemandMsg");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      msg.className = "wh-msg";
      msg.textContent = "";
      var source = root.querySelector("#whDemandSource").value;
      if (!source) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите источник остатков.";
        return;
      }
      var submitBtn = root.querySelector("#whDemandSubmit");
      submitBtn.disabled = true;
      msg.textContent =
        source === "yandex"
          ? "Запрашиваем остатки FBY по всем кластерам, поставки и заказы Яндекса за 30 дней. Обычно это занимает до нескольких минут."
          : "Запрашиваем остатки, поставки и заказы WB за 30 дней. Обычно это занимает до нескольких минут.";
      var url = "/api/warehouse/reports/demand/export?source=" + encodeURIComponent(source);
      fetch(url, { credentials: "include" })
        .then(function (r) {
          var stats = parseHeaderJson("X-Product-Demand-Stats", r.headers);
          if (!r.ok) {
            return r.text().then(function (text) {
              var detail = text || "HTTP " + r.status;
              try {
                var json = JSON.parse(text);
                if (json && json.detail) detail = json.detail;
              } catch (e2) {}
              throw new Error(typeof detail === "string" ? detail : "Не удалось сформировать отчёт");
            });
          }
          return r.blob().then(function (blob) {
            return { blob: blob, stats: stats };
          });
        })
        .then(function (result) {
          var stats = result.stats || {};
          var filename =
            stats.filename ||
            (source === "yandex"
              ? "potrebnost_tovarov_yandex.xlsx"
              : "potrebnost_tovarov_wb.xlsx");
          downloadBlob(result.blob, filename);
          var extra = "";
          if (stats.missing_name_count) {
            extra = " Без названия в каталоге: " + stats.missing_name_count + " арт.";
          }
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Готово. Позиций: " +
            (stats.rows || 0) +
            ", всего: " +
            (stats.total || 0) +
            ", продажи за 30 дней: " +
            (stats.sales_30 || 0) +
            ", потребность за 30 дней: " +
            (stats.remain_30 || 0) +
            "." +
            extra +
            " Файл скачан.";
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function renderProductDemand(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-placeholder">Загрузка...</p>';
    shell()
      .fetchJson("/api/warehouse/reports/demand/meta")
      .then(function (data) {
        var sources = (data && data.sources) || [];
        var wbOk = data && data.wb_configured !== false;
        var yandexOk = data && data.yandex_configured !== false;
        if (!wbOk && !yandexOk) {
          root.innerHTML =
            '<div class="wh-route-card">' +
            '<p class="wh-msg wh-msg-error">Не заданы WB_API_TOKEN и YANDEX_API_KEY. Для WB нужен токен с категориями «Аналитика» и «Поставки», для Яндекса — ключ Partner API.</p>' +
            "</div>";
          return;
        }
        root.innerHTML =
          '<div class="wh-route-card">' +
          '<p class="wh-muted">Строки — вся номенклатура каталога и артикулы с продажами выбранного маркетплейса, даже если остаток ноль. ' +
          "Для WB количество — сумма округов «Склад WB РФ …» (ЦФО, СФО и т.д.), без именных складов. Для Яндекса — сумма «доступно к заказу» по всем кластерам FBY. " +
          "Продажи за 30 дней — заказы площадки. За 60 и 90 дней — продажи за 30 дней, умноженные на 2 и на 3. " +
          "Потребность — продажи минус «Всего». Значения могут быть отрицательными. Сейчас работают «Склады WB» и «Склады Яндекса».</p>" +
          '<form id="whDemandForm" class="wh-reports-form">' +
          '<label><span>Источник остатков</span><select id="whDemandSource" required>' +
          sourceOptionsHtml(sources, "wb") +
          "</select></label>" +
          '<div class="wh-tools-actions">' +
          '<button type="submit" class="wh-btn wh-btn-primary" id="whDemandSubmit">Сформировать Excel</button>' +
          "</div>" +
          "</form>" +
          '<p class="wh-msg" id="whDemandMsg"></p>' +
          "</div>";
        bindProductDemand(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function monthStartValue() {
    var now = new Date();
    var m = String(now.getMonth() + 1);
    if (m.length < 2) m = "0" + m;
    return now.getFullYear() + "-" + m + "-01";
  }

  function todayValue() {
    var now = new Date();
    var m = String(now.getMonth() + 1);
    var d = String(now.getDate());
    if (m.length < 2) m = "0" + m;
    if (d.length < 2) d = "0" + d;
    return now.getFullYear() + "-" + m + "-" + d;
  }

  function bindSalesReport(root) {
    var form = root.querySelector("#whSalesReportForm");
    var msg = root.querySelector("#whSalesReportMsg");
    if (!form) return;
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      msg.className = "wh-msg";
      msg.textContent = "";
      var marketplace = root.querySelector("#whSalesReportMp").value;
      var dateFrom = root.querySelector("#whSalesReportFrom").value;
      var dateTo = root.querySelector("#whSalesReportTo").value;
      if (!marketplace) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите маркетплейс.";
        return;
      }
      if (!dateFrom || !dateTo) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Укажите период.";
        return;
      }
      var submitBtn = root.querySelector("#whSalesReportSubmit");
      submitBtn.disabled = true;
      msg.textContent = "Формируем отчёт…";
      var url =
        "/api/warehouse/reports/sales-report/export?marketplace=" +
        encodeURIComponent(marketplace) +
        "&date_from=" +
        encodeURIComponent(dateFrom) +
        "&date_to=" +
        encodeURIComponent(dateTo);
      fetch(url, { credentials: "include" })
        .then(function (r) {
          var stats = parseHeaderJson("X-Sales-Report-Stats", r.headers);
          if (!r.ok) {
            return r.text().then(function (text) {
              var detail = text || "HTTP " + r.status;
              try {
                var json = JSON.parse(text);
                if (json && json.detail) detail = json.detail;
              } catch (e2) {}
              throw new Error(typeof detail === "string" ? detail : "Не удалось сформировать отчёт");
            });
          }
          return r.blob().then(function (blob) {
            return { blob: blob, stats: stats };
          });
        })
        .then(function (result) {
          var stats = result.stats || {};
          var mp = String(stats.marketplace || marketplace).replace(/\s+/g, "_");
          downloadBlob(
            result.blob,
            "otchet_prodazhi_" + mp + "_" + dateFrom + "_" + dateTo + ".xlsx"
          );
          var extra = "";
          if (stats.missing_amount_count) {
            extra =
              " Без суммы (нет цены с НДС): " + stats.missing_amount_count + " арт.";
          }
          var sumText = stats.sum === "" || stats.sum == null ? "—" : formatMoney(stats.sum);
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Готово. Позиций: " +
            (stats.rows || 0) +
            ", количество: " +
            (stats.quantity || 0) +
            ", сумма: " +
            sumText +
            "." +
            extra +
            " Файл скачан.";
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function renderSalesReport(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = '<p class="wh-placeholder">Загрузка...</p>';
    shell()
      .fetchJson("/api/warehouse/reports/sales-report/meta")
      .then(function (data) {
        var marketplaces = (data && data.marketplaces) || [];
        root.innerHTML =
          '<div class="wh-route-card">' +
          '<p class="wh-muted">Заказы выбранного маркетплейса за период, свёрнутые по артикулу. ' +
          "Сумма считается по полю «Цена с НДС» в заказе. На Wildberries это поле пока не заполняется — сумма будет пустой. " +
          "На Яндекс Маркете сумма выводится из цены заказа.</p>" +
          '<form id="whSalesReportForm" class="wh-reports-form">' +
          '<label><span>Маркетплейс</span><select id="whSalesReportMp" required>' +
          '<option value="">— выберите —</option>' +
          optionsHtml(marketplaces, "id", "title", "") +
          "</select></label>" +
          '<label><span>С</span><input type="date" id="whSalesReportFrom" required value="' +
          esc(monthStartValue()) +
          '" /></label>' +
          '<label><span>По</span><input type="date" id="whSalesReportTo" required value="' +
          esc(todayValue()) +
          '" /></label>' +
          '<div class="wh-tools-actions">' +
          '<button type="submit" class="wh-btn wh-btn-primary" id="whSalesReportSubmit">Сформировать Excel</button>' +
          "</div>" +
          "</form>" +
          '<p class="wh-msg" id="whSalesReportMsg"></p>' +
          "</div>";
        bindSalesReport(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function render(tab, item) {
    if (item.id === "sales-analysis") {
      renderSalesAnalysis(tab, item);
      return;
    }
    if (item.id === "sales-report") {
      renderSalesReport(tab, item);
      return;
    }
    if (item.id === "wb-acquiring") {
      renderWbAcquiring(tab, item);
      return;
    }
    if (item.id === "stock-by-warehouse") {
      renderStockByWarehouse(tab, item);
      return;
    }
    if (item.id === "demand") {
      renderProductDemand(tab, item);
      return;
    }
    shell().contentTitleEl.textContent = item.title;
    shell().contentBreadcrumbEl.textContent = tab.title + " → " + item.title;
    panelEl().hidden = true;
    var ph = shell().contentPlaceholderEl;
    ph.hidden = false;
    ph.textContent =
      "Раздел «" + item.title + "» пока не реализован. Навигация подготовлена — функционал добавим позже.";
  }

  global.WhReports = { render: render };
})(window);
