(function (global) {
  var CONFIGURE_VALUE = "__configure__";
  var meta = { groups: [], units: [], marking_types: [], price_types: [] };
  var listFilters = {};
  var listPage = 1;
  var LIST_PAGE_SIZE = 50;
  var filterPanelOpen = false;
  var editingId = null;
  var formIsKit = false;
  var kitComponents = [];
  var selectedProductIds = new Set();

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

  function loadMeta() {
    return fetchJson("/api/warehouse/catalog/meta").then(function (data) {
      meta.groups = data.groups || [];
      meta.units = data.units || [];
      meta.marking_types = data.marking_types || [];
      meta.price_types = data.price_types || [];
      return meta;
    });
  }

  function productThumbCell(imageUrl) {
    var u = String(imageUrl || "").trim();
    if (!u) return '<td class="wh-cat-thumb-cell"></td>';
    return (
      '<td class="wh-cat-thumb-cell">' +
      '<img class="wh-cat-thumb" src="' + esc(u) + '" alt="" loading="lazy" ' +
      'onerror="this.remove()" /></td>'
    );
  }

  function formatPriceInput(value) {
    if (value === null || value === undefined || value === "") return "";
    return String(value);
  }

  function renderProductPriceFields(prices) {
    var byType = {};
    (prices || []).forEach(function (row) {
      byType[String(row.price_type_id)] = row.price;
    });
    var types = meta.price_types || [];
    if (!types.length) {
      return '<p class="wh-msg">Нет видов цен. Добавьте их в разделе «Виды цен».</p>';
    }
    return types
      .map(function (pt) {
        var val = formatPriceInput(byType[String(pt.id)]);
        return (
          '<div><label>' + esc(pt.name) + '</label>' +
          '<input type="text" class="wh-cat-price-input" data-price-type-id="' + esc(pt.id) + '" ' +
          'value="' + esc(val) + '" placeholder="Не задана" inputmode="decimal" /></div>'
        );
      })
      .join("");
  }

  function defaultUnitId() {
    for (var i = 0; i < meta.units.length; i++) {
      if (meta.units[i].is_default) return meta.units[i].id;
    }
    return meta.units[0] ? meta.units[0].id : null;
  }

  function defaultMarkingId() {
    for (var i = 0; i < meta.marking_types.length; i++) {
      if (meta.marking_types[i].is_default) return meta.marking_types[i].id;
    }
    return meta.marking_types[0] ? meta.marking_types[0].id : null;
  }

  function parseMmNumber(raw) {
    var text = String(raw || "").trim().replace(",", ".");
    if (!text) return null;
    var val = parseFloat(text);
    if (Number.isNaN(val) || val < 0) return null;
    return val;
  }

  function formatMmNumber(val) {
    if (val == null || Number.isNaN(val)) return "";
    return String(val % 1 === 0 ? val : parseFloat(val.toFixed(6)));
  }

  function calcVolumeLiters(width, height, length) {
    var w = parseMmNumber(width);
    var h = parseMmNumber(height);
    var l = parseMmNumber(length);
    if (w == null || h == null || l == null) return "";
    return formatMmNumber((w * h * l) / 1000000);
  }

  function bindVolumeHints(root) {
    var widthEl = root.querySelector("#whPrWidth");
    var heightEl = root.querySelector("#whPrHeight");
    var lengthEl = root.querySelector("#whPrLength");
    var volumeEl = root.querySelector("#whPrVolume");
    if (!widthEl || !heightEl || !lengthEl || !volumeEl) return;
    function sync() {
      var calc = calcVolumeLiters(widthEl.value, heightEl.value, lengthEl.value);
      if (!volumeEl.value.trim()) {
        volumeEl.placeholder = calc ? "≈ " + calc + " л" : "Считается из габаритов (л)";
      } else {
        volumeEl.placeholder = "Указан вручную";
      }
    }
    [widthEl, heightEl, lengthEl, volumeEl].forEach(function (el) {
      el.addEventListener("input", sync);
    });
    sync();
  }

  function bindShelfLife(root) {
    var cb = root.querySelector("#whPrHasShelfLife");
    var yearsRow = root.querySelector("#whPrShelfLifeYearsRow");
    var yearsEl = root.querySelector("#whPrShelfLifeYears");
    if (!cb || !yearsRow || !yearsEl) return;
    function sync() {
      yearsRow.hidden = !cb.checked;
      if (!cb.checked) yearsEl.value = "";
    }
    cb.addEventListener("change", sync);
    sync();
  }

  function buildSelectOptions(items, selectedId) {
    var html = '<option value="">—</option>';
    (items || []).forEach(function (it) {
      var sel = String(selectedId || "") === String(it.id) ? " selected" : "";
      html += '<option value="' + esc(it.id) + '"' + sel + ">" + esc(it.name) + "</option>";
    });
    html += '<option value="' + CONFIGURE_VALUE + '">Настроить…</option>';
    return html;
  }

  function bindConfigureSelect(selectEl, onConfigure) {
    if (!selectEl) return;
    selectEl.addEventListener("change", function () {
      if (selectEl.value === CONFIGURE_VALUE) {
        var prev = selectEl.getAttribute("data-prev") || "";
        selectEl.value = prev;
        onConfigure();
      } else {
        selectEl.setAttribute("data-prev", selectEl.value);
      }
    });
  }

  function openModal(title, bodyHtml, onSave) {
    var backdrop = document.createElement("div");
    backdrop.className = "wh-modal-backdrop";
    backdrop.innerHTML =
      '<div class="wh-modal wh-modal-wide" role="dialog">' +
      '<div class="wh-modal-header"><h3>' +
      esc(title) +
      '</h3><button type="button" class="wh-modal-close" aria-label="Закрыть">&times;</button></div>' +
      '<div class="wh-modal-body">' +
      bodyHtml +
      "</div>" +
      '<div class="wh-modal-footer">' +
      '<button type="button" class="wh-btn wh-btn-primary wh-modal-save">Сохранить</button>' +
      '<button type="button" class="wh-btn wh-modal-cancel">Отмена</button>' +
      "</div></div>";
    document.body.appendChild(backdrop);
    function close() {
      backdrop.remove();
    }
    backdrop.querySelector(".wh-modal-close").addEventListener("click", close);
    backdrop.querySelector(".wh-modal-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });
    backdrop.querySelector(".wh-modal-save").addEventListener("click", function () {
      onSave(backdrop, close);
    });
    return backdrop;
  }

  function modalDictEditor(title, apiPath, key, keepDefault, onDone, extras) {
    if (extras === true) extras = { comment: true };
    extras = extras || {};
    var rows = (meta[key] || []).map(function (item) {
      return (
        '<div class="wh-modal-row wh-crm-dict-row" data-id="' +
        esc(item.id) +
        '"><input type="text" class="wh-crm-dict-name" value="' +
        esc(item.name) +
        '" placeholder="Название" />' +
        (extras.comment
          ? '<input type="text" class="wh-crm-dict-comment" value="' +
            esc(item.comment || "") +
            '" placeholder="Комментарий" />'
          : "") +
        (extras.cost
          ? '<input type="number" step="any" class="wh-crm-dict-cost" value="' +
            esc(item.cost != null ? item.cost : "") +
            '" placeholder="Стоимость" />'
          : "") +
        (keepDefault && item.is_default
          ? '<span class="wh-crm-dict-tag">по умолчанию</span>'
          : '<button type="button" class="wh-btn wh-btn-sm wh-crm-dict-remove">Удалить</button>') +
        "</div>"
      );
    });
    var rowsId = "whCatRows" + key;
    var addId = "whCatAdd" + key;
    openModal(
      title,
      '<div id="' + rowsId + '">' + rows.join("") + "</div>" +
        '<button type="button" class="wh-btn wh-btn-sm" id="' + addId + '">+ Добавить</button>',
      function (backdrop, close) {
        var items = [];
        var rows = backdrop.querySelectorAll(".wh-crm-dict-row");
        for (var i = 0; i < rows.length; i++) {
          var row = rows[i];
          var name = row.querySelector(".wh-crm-dict-name").value.trim();
          if (!name) continue;
          var item = { name: name };
          var id = row.getAttribute("data-id");
          if (id) item.id = parseInt(id, 10);
          if (extras.comment) {
            var commentEl = row.querySelector(".wh-crm-dict-comment");
            item.comment = commentEl ? commentEl.value.trim() : "";
          }
          if (extras.cost) {
            var costEl = row.querySelector(".wh-crm-dict-cost");
            var costRaw = costEl ? costEl.value.trim() : "";
            if (costRaw) {
              var costNum = parseFloat(costRaw.replace(",", "."));
              if (Number.isNaN(costNum)) {
                alert("Стоимость должна быть числом");
                return;
              }
              item.cost = costNum;
            } else {
              item.cost = null;
            }
          }
          items.push(item);
        }
        fetchJson(apiPath, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: items }),
        })
          .then(function (data) {
            meta[key] = data[key] || [];
            close();
            if (onDone) onDone();
          })
          .catch(function (err) {
            alert(err.message || "Ошибка сохранения");
          });
      }
    );
    var backdrop = document.querySelector(".wh-modal-backdrop:last-of-type");
    if (!backdrop) return;
    backdrop.querySelector("#" + addId).addEventListener("click", function () {
      var row = document.createElement("div");
      row.className = "wh-modal-row wh-crm-dict-row";
      row.innerHTML =
        '<input type="text" class="wh-crm-dict-name" placeholder="Название" />' +
        (extras.comment ? '<input type="text" class="wh-crm-dict-comment" placeholder="Комментарий" />' : "") +
        (extras.cost
          ? '<input type="number" step="any" class="wh-crm-dict-cost" placeholder="Стоимость" />'
          : "") +
        '<button type="button" class="wh-btn wh-btn-sm wh-crm-dict-remove">Удалить</button>';
      backdrop.querySelector("#" + rowsId).appendChild(row);
    });
    backdrop.addEventListener("click", function (e) {
      if (e.target.classList.contains("wh-crm-dict-remove")) {
        e.target.closest(".wh-crm-dict-row").remove();
      }
    });
  }

  function filtersQuery() {
    var parts = [];
    Object.keys(listFilters).forEach(function (k) {
      if (listFilters[k]) parts.push(encodeURIComponent(k) + "=" + encodeURIComponent(listFilters[k]));
    });
    return parts.length ? "?" + parts.join("&") : "";
  }

  function listQuery() {
    var base = filtersQuery();
    var pagePart = "page=" + encodeURIComponent(String(listPage || 1));
    return base ? base + "&" + pagePart : "?" + pagePart;
  }

  function renderPager(total, page, pages) {
    total = Number(total || 0);
    page = Number(page || 1);
    pages = Number(pages || 1);
    if (total <= 0) {
      return '<p class="wh-cat-pager-info">Нет товаров</p>';
    }
    var from = (page - 1) * LIST_PAGE_SIZE + 1;
    var to = Math.min(page * LIST_PAGE_SIZE, total);
    return (
      '<div class="wh-cat-pager">' +
      '<button type="button" class="wh-btn" id="whCatPrevPage"' +
      (page <= 1 ? " disabled" : "") +
      ">Назад</button>" +
      '<span class="wh-cat-pager-info">' +
      from +
      "–" +
      to +
      " из " +
      total +
      " · стр. " +
      page +
      " из " +
      pages +
      "</span>" +
      '<button type="button" class="wh-btn" id="whCatNextPage"' +
      (page >= pages ? " disabled" : "") +
      ">Вперёд</button>" +
      "</div>"
    );
  }

  function readFilterPanel(root) {
    var f = {};
    var q = root.querySelector("#whCatQuickSearch");
    if (q && q.value.trim()) f.q = q.value.trim();
    root.querySelectorAll("[data-filter]").forEach(function (el) {
      var key = el.getAttribute("data-filter");
      var val = el.value.trim();
      if (val) f[key] = val;
    });
    return f;
  }

  function filterField(key, label, type, items) {
    var val = esc(listFilters[key] || "");
    if (type === "select") {
      var opts = '<option value="">—</option>';
      (items || []).forEach(function (it) {
        var sel = String(listFilters[key] || "") === String(it.id) ? " selected" : "";
        opts += '<option value="' + esc(it.id) + '"' + sel + ">" + esc(it.name) + "</option>";
      });
      return (
        '<div><label>' + esc(label) + '</label><select data-filter="' + key + '">' + opts + "</select></div>"
      );
    }
    if (type === "kind") {
      var kinds = [
        { v: "", t: "—" },
        { v: "product", t: "Товар" },
        { v: "kit", t: "Комплект" },
      ];
      var kindOpts = kinds
        .map(function (k) {
          var sel = listFilters.kind === k.v ? " selected" : "";
          return '<option value="' + esc(k.v) + '"' + sel + ">" + esc(k.t) + "</option>";
        })
        .join("");
      return (
        '<div><label>' + esc(label) + '</label><select data-filter="kind">' + kindOpts + "</select></div>"
      );
    }
    return (
      '<div><label>' + esc(label) + '</label><input type="text" data-filter="' + key + '" value="' + val + '" /></div>'
    );
  }

  function renderFilterPanel() {
    return (
      '<div class="wh-crm-filters' + (filterPanelOpen ? "" : " hidden") + '" id="whCatFilters">' +
      '<h4 class="wh-crm-section-title">Фильтр по полям</h4>' +
      '<div class="wh-crm-filter-grid">' +
      filterField("kind", "Тип", "kind") +
      filterField("name", "Название", "text") +
      filterField("sku", "Артикул", "text") +
      filterField("code", "Код", "text") +
      filterField("external_code", "Внешний код", "text") +
      filterField("group_id", "Группа", "select", meta.groups) +
      filterField("unit_id", "Ед. изм.", "select", meta.units) +
      filterField("marking_type_id", "Маркировка", "select", meta.marking_types) +
      filterField("country", "Страна", "text") +
      filterField("barcode", "Штрихкод", "text") +
      filterField("description", "Описание", "text") +
      filterField("weight", "Вес", "text") +
      filterField("width_mm", "Ширина, мм", "text") +
      filterField("height_mm", "Высота, мм", "text") +
      filterField("length_mm", "Длина, мм", "text") +
      filterField("volume", "Объем, л", "text") +
      "</div>" +
      '<div class="wh-form-actions">' +
      '<button type="button" class="wh-btn wh-btn-primary" id="whCatApplyFilter">Применить</button>' +
      '<button type="button" class="wh-btn" id="whCatResetFilter">Сбросить</button>' +
      "</div></div>"
    );
  }

  function renderListTable(items) {
    if (!items.length) return '<p class="wh-msg">Товары не найдены.</p>';
    var rows = items
      .map(function (p) {
        var typeLabel = p.is_kit
          ? '<span class="wh-badge wh-badge-admin">комплект</span>'
          : "товар";
        var checked = selectedProductIds.has(p.id) ? " checked" : "";
        var printBtn =
          global.WhBarcodePrint && global.WhBarcodePrint.printButtonHtml
            ? global.WhBarcodePrint.printButtonHtml(p.id, p.sku, p.name)
            : "";
        return (
          "<tr data-id=\"" + p.id + '">' +
          '<td class="wh-cat-select-col"><input type="checkbox" class="wh-cat-select-cb" data-id="' +
          esc(p.id) +
          '"' +
          checked +
          ' aria-label="Выбрать" /></td>' +
          productThumbCell(p.image_url) +
          "<td>" + esc(p.name) + "</td>" +
          "<td>" + typeLabel + "</td>" +
          "<td><code>" + esc(p.sku) + "</code></td>" +
          "<td><code>" + esc(p.code) + "</code></td>" +
          "<td>" + esc(p.group_name || "—") + "</td>" +
          "<td>" + esc(p.unit_name || "—") + "</td>" +
          "<td>" + esc(p.barcode_count || 0) + "</td>" +
          '<td class="wh-barcode-print-col">' + printBtn + "</td></tr>"
        );
      })
      .join("");
    return (
      '<table class="wh-employees-table wh-crm-table"><thead><tr>' +
      '<th class="wh-cat-select-col"><input type="checkbox" id="whCatSelectAll" title="Выбрать все" aria-label="Выбрать все" /></th>' +
      "<th></th><th>Название</th><th>Тип</th><th>Артикул</th><th>Код</th><th>Группа</th><th>Ед.</th><th>ШК</th><th>Печать</th>" +
      "</tr></thead><tbody>" + rows + "</tbody></table>"
    );
  }

  function updateBulkDeleteButton(root) {
    var btn = root.querySelector("#whCatBulkDelete");
    if (!btn) return;
    var n = selectedProductIds.size;
    btn.disabled = n === 0;
    btn.textContent = n > 0 ? "Удалить выбранные (" + n + ")" : "Удалить выбранные";
  }

  function syncSelectAllCheckbox(root) {
    var selectAll = root.querySelector("#whCatSelectAll");
    var boxes = root.querySelectorAll(".wh-cat-select-cb");
    if (!selectAll) return;
    if (!boxes.length) {
      selectAll.checked = false;
      selectAll.indeterminate = false;
      return;
    }
    var checked = root.querySelectorAll(".wh-cat-select-cb:checked").length;
    selectAll.checked = checked === boxes.length;
    selectAll.indeterminate = checked > 0 && checked < boxes.length;
  }

  function renderList() {
    var root = panelEl();
    root.innerHTML = "<p class=\"wh-msg\">Загрузка…</p>";
    fetchJson("/api/warehouse/catalog/products" + listQuery())
      .then(function (data) {
        listPage = Number(data.page || 1);
        root.innerHTML =
          '<div class="wh-crm-toolbar">' +
          '<input type="search" id="whCatQuickSearch" class="wh-crm-search" placeholder="Быстрый поиск…" value="' + esc(listFilters.q || "") + '" />' +
          '<button type="button" class="wh-btn" id="whCatToggleFilter">Фильтр</button>' +
          '<button type="button" class="wh-btn" id="whCatBulkImport">Массовая загрузка</button>' +
          '<button type="button" class="wh-btn" id="whCatBulkExport">Выгрузить Excel</button>' +
          '<button type="button" class="wh-btn" id="whCatBarcodeImport">Штрихкоды Excel</button>' +
          '<button type="button" class="wh-btn wh-btn-danger" id="whCatBulkDelete" disabled>Удалить выбранные</button>' +
          '<button type="button" class="wh-btn wh-btn-primary" id="whCatCreate">+ Товар</button>' +
          '<button type="button" class="wh-btn" id="whCatCreateKit">+ Комплект</button>' +
          "</div>" +
          renderFilterPanel() +
          '<div id="whCatListWrap"></div>' +
          renderPager(data.total, data.page, data.pages);
        root.querySelector("#whCatListWrap").innerHTML = renderListTable(data.products || []);
        bindListEvents(root);
        updateBulkDeleteButton(root);
        syncSelectAllCheckbox(root);
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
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
    }, 1000);
  }

  function downloadBase64Xlsx(b64, filename) {
    var binary = atob(b64);
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    downloadBlob(
      new Blob([bytes], {
        type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
      }),
      filename
    );
  }

  function openPriceTypeImportModal(root) {
    var backdrop = document.createElement("div");
    backdrop.className = "wh-modal-backdrop";
    backdrop.innerHTML =
      '<div class="wh-modal wh-modal-wide" role="dialog">' +
      '<div class="wh-modal-header"><h3>Массовая загрузка цен</h3>' +
      '<button type="button" class="wh-modal-close" aria-label="Закрыть">&times;</button></div>' +
      '<div class="wh-modal-body">' +
      "<p>Укажите название вида цен в ячейке B1 шаблона. Если вид цен уже существует — цены обновятся в нём, иначе будет создан новый.</p>" +
      '<div class="wh-import-actions">' +
      '<button type="button" class="wh-btn" id="whPtImportTemplate">Скачать шаблон Excel</button>' +
      "</div>" +
      '<label class="wh-import-file-label">Файл для загрузки<input type="file" id="whPtImportFile" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" /></label>' +
      '<p class="wh-msg" id="whPtImportMsg"></p>' +
      "</div>" +
      '<div class="wh-modal-footer">' +
      '<button type="button" class="wh-btn wh-btn-primary" id="whPtImportSubmit">Загрузить</button>' +
      '<button type="button" class="wh-btn wh-modal-cancel">Отмена</button>' +
      "</div></div>";
    document.body.appendChild(backdrop);

    function close() {
      backdrop.remove();
    }

    backdrop.querySelector(".wh-modal-close").addEventListener("click", close);
    backdrop.querySelector(".wh-modal-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });

    backdrop.querySelector("#whPtImportTemplate").addEventListener("click", function () {
      fetch("/api/warehouse/catalog/price-types/import/template", { credentials: "include" })
        .then(function (r) {
          if (!r.ok) throw new Error("Не удалось скачать шаблон");
          return r.blob();
        })
        .then(function (blob) {
          downloadBlob(blob, "price_type_prices_template.xlsx");
        })
        .catch(function (err) {
          var msg = backdrop.querySelector("#whPtImportMsg");
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка скачивания шаблона";
        });
    });

    backdrop.querySelector("#whPtImportSubmit").addEventListener("click", function () {
      var fileInput = backdrop.querySelector("#whPtImportFile");
      var msg = backdrop.querySelector("#whPtImportMsg");
      var submitBtn = backdrop.querySelector("#whPtImportSubmit");
      msg.textContent = "";
      msg.className = "wh-msg";
      if (!fileInput.files || !fileInput.files.length) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите файл Excel (.xlsx)";
        return;
      }
      var formData = new FormData();
      formData.append("file", fileInput.files[0]);
      submitBtn.disabled = true;
      msg.textContent = "Обработка файла…";
      fetch("/api/warehouse/catalog/price-types/import", {
        method: "POST",
        credentials: "include",
        body: formData,
      })
        .then(function (r) {
          return r.text().then(function (text) {
            var json = null;
            try {
              json = text ? JSON.parse(text) : null;
            } catch (e) {
              json = null;
            }
            if (!r.ok) {
              var detail = json && json.detail != null ? json.detail : text || "HTTP " + r.status;
              if (typeof detail === "object" && detail.msg) detail = detail.msg;
              throw new Error(typeof detail === "string" ? detail : "Ошибка загрузки");
            }
            return json || {};
          });
        })
        .then(function (data) {
          if (data.error_report_b64) {
            downloadBase64Xlsx(data.error_report_b64, "price_type_import_errors.xlsx");
          }
          return loadMeta().then(function () {
            renderPriceTypeList(root);
            return data;
          });
        })
        .then(function (data) {
          var createdNote = data.created_price_type ? " Создан новый вид цен." : "";
          if (data.failed > 0) {
            msg.className = "wh-msg wh-msg-error";
            msg.textContent =
              "Вид цен: «" +
              (data.price_type_name || "") +
              "». Обновлено цен: " +
              (data.updated || 0) +
              ". Ошибок в строках: " +
              data.failed +
              ". Скачан файл с описанием проблем." +
              createdNote;
            return;
          }
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Вид цен: «" +
            (data.price_type_name || "") +
            "». Обновлено цен: " +
            (data.updated || 0) +
            "." +
            createdNote;
          setTimeout(close, 1500);
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка загрузки";
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function openBarcodeImportModal() {
    var backdrop = document.createElement("div");
    backdrop.className = "wh-modal-backdrop";
    backdrop.innerHTML =
      '<div class="wh-modal wh-modal-wide" role="dialog">' +
      '<div class="wh-modal-header"><h3>Массовая загрузка штрихкодов</h3>' +
      '<button type="button" class="wh-modal-close" aria-label="Закрыть">&times;</button></div>' +
      '<div class="wh-modal-body">' +
      "<p>Загрузите Excel: для существующих ШК обновятся название и группа, новые ШК будут добавлены к товару.</p>" +
      '<div class="wh-import-actions">' +
      '<a class="wh-btn" id="whBcImportTemplate" href="/api/warehouse/catalog/barcodes/import/template">Скачать шаблон Excel</a>' +
      "</div>" +
      '<label class="wh-import-file-label">Файл для загрузки<input type="file" id="whBcImportFile" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" /></label>' +
      '<p class="wh-msg" id="whBcImportMsg"></p>' +
      "</div>" +
      '<div class="wh-modal-footer">' +
      '<button type="button" class="wh-btn wh-btn-primary" id="whBcImportSubmit">Загрузить</button>' +
      '<button type="button" class="wh-btn wh-modal-cancel">Отмена</button>' +
      "</div></div>";
    document.body.appendChild(backdrop);

    function close() {
      backdrop.remove();
    }

    backdrop.querySelector(".wh-modal-close").addEventListener("click", close);
    backdrop.querySelector(".wh-modal-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });

    backdrop.querySelector("#whBcImportTemplate").addEventListener("click", function (e) {
      e.preventDefault();
      fetch("/api/warehouse/catalog/barcodes/import/template", { credentials: "include" })
        .then(function (r) {
          if (!r.ok) throw new Error("Не удалось скачать шаблон");
          return r.blob();
        })
        .then(function (blob) {
          downloadBlob(blob, "catalog_barcodes_template.xlsx");
        })
        .catch(function (err) {
          var msg = backdrop.querySelector("#whBcImportMsg");
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка скачивания шаблона";
        });
    });

    backdrop.querySelector("#whBcImportSubmit").addEventListener("click", function () {
      var fileInput = backdrop.querySelector("#whBcImportFile");
      var msg = backdrop.querySelector("#whBcImportMsg");
      var submitBtn = backdrop.querySelector("#whBcImportSubmit");
      msg.textContent = "";
      msg.className = "wh-msg";
      if (!fileInput.files || !fileInput.files.length) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите файл Excel (.xlsx)";
        return;
      }
      var formData = new FormData();
      formData.append("file", fileInput.files[0]);
      submitBtn.disabled = true;
      msg.textContent = "Обработка файла…";
      fetch("/api/warehouse/catalog/barcodes/import", {
        method: "POST",
        credentials: "include",
        body: formData,
      })
        .then(function (r) {
          var ct = (r.headers.get("content-type") || "").toLowerCase();
          if (ct.indexOf("spreadsheetml") !== -1 || ct.indexOf("octet-stream") !== -1) {
            return r.blob().then(function (blob) {
              return {
                kind: "errors",
                blob: blob,
                created: r.headers.get("X-Import-Created") || "0",
                updated: r.headers.get("X-Import-Updated") || "0",
                failed: r.headers.get("X-Import-Failed") || "0",
              };
            });
          }
          return r.json().then(function (data) {
            if (!r.ok) throw new Error((data && data.detail) || "HTTP " + r.status);
            return { kind: "ok", data: data };
          });
        })
        .then(function (result) {
          if (result.kind === "errors") {
            downloadBlob(result.blob, "catalog_barcodes_import_errors.xlsx");
            msg.className = "wh-msg wh-msg-error";
            msg.textContent =
              "Добавлено: " +
              result.created +
              ", обновлено: " +
              result.updated +
              ", ошибок: " +
              result.failed +
              ". Скачан файл с описанием проблем.";
            return;
          }
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Добавлено штрихкодов: " +
            (result.data.created || 0) +
            ", обновлено: " +
            (result.data.updated || 0) +
            ".";
          setTimeout(close, 1500);
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка загрузки";
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function openBulkImportModal() {
    var backdrop = document.createElement("div");
    backdrop.className = "wh-modal-backdrop";
    backdrop.innerHTML =
      '<div class="wh-modal wh-modal-wide" role="dialog">' +
      '<div class="wh-modal-header"><h3>Массовая загрузка товаров</h3>' +
      '<button type="button" class="wh-modal-close" aria-label="Закрыть">&times;</button></div>' +
      '<div class="wh-modal-body">' +
      "<p>Загрузите Excel-файл по шаблону. Существующие товары обновляются по артикулу. Комплекты через импорт изменить нельзя.</p>" +
      '<div class="wh-import-actions">' +
      '<a class="wh-btn" id="whCatImportTemplate" href="/api/warehouse/catalog/products/import/template">Скачать шаблон Excel</a>' +
      "</div>" +
      '<label class="wh-import-file-label">Файл для загрузки<input type="file" id="whCatImportFile" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" /></label>' +
      '<p class="wh-msg" id="whCatImportMsg"></p>' +
      "</div>" +
      '<div class="wh-modal-footer">' +
      '<button type="button" class="wh-btn wh-btn-primary" id="whCatImportSubmit">Загрузить</button>' +
      '<button type="button" class="wh-btn wh-modal-cancel">Отмена</button>' +
      "</div></div>";
    document.body.appendChild(backdrop);

    function close() {
      backdrop.remove();
    }

    backdrop.querySelector(".wh-modal-close").addEventListener("click", close);
    backdrop.querySelector(".wh-modal-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });

    backdrop.querySelector("#whCatImportTemplate").addEventListener("click", function (e) {
      e.preventDefault();
      fetch("/api/warehouse/catalog/products/import/template", { credentials: "include" })
        .then(function (r) {
          if (!r.ok) throw new Error("Не удалось скачать шаблон");
          return r.blob();
        })
        .then(function (blob) {
          downloadBlob(blob, "catalog_products_template.xlsx");
        })
        .catch(function (err) {
          var msg = backdrop.querySelector("#whCatImportMsg");
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка скачивания шаблона";
        });
    });

    backdrop.querySelector("#whCatImportSubmit").addEventListener("click", function () {
      var fileInput = backdrop.querySelector("#whCatImportFile");
      var msg = backdrop.querySelector("#whCatImportMsg");
      var submitBtn = backdrop.querySelector("#whCatImportSubmit");
      msg.textContent = "";
      msg.className = "wh-msg";
      if (!fileInput.files || !fileInput.files.length) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = "Выберите файл Excel (.xlsx)";
        return;
      }
      var formData = new FormData();
      formData.append("file", fileInput.files[0]);
      submitBtn.disabled = true;
      msg.textContent = "Обработка файла…";
      fetch("/api/warehouse/catalog/products/import", {
        method: "POST",
        credentials: "include",
        body: formData,
      })
        .then(function (r) {
          var ct = (r.headers.get("content-type") || "").toLowerCase();
          if (ct.indexOf("spreadsheetml") !== -1 || ct.indexOf("octet-stream") !== -1) {
            var created = parseInt(r.headers.get("X-Import-Created") || "0", 10) || 0;
            var updated = parseInt(r.headers.get("X-Import-Updated") || "0", 10) || 0;
            var failed = parseInt(r.headers.get("X-Import-Failed") || "0", 10) || 0;
            return r.blob().then(function (blob) {
              return { kind: "errors", blob: blob, created: created, updated: updated, failed: failed };
            });
          }
          return r.text().then(function (text) {
            var json = null;
            try {
              json = text ? JSON.parse(text) : null;
            } catch (e) {
              json = null;
            }
            if (!r.ok) {
              var detail = json && json.detail != null ? json.detail : text || "HTTP " + r.status;
              if (typeof detail === "object" && detail.msg) detail = detail.msg;
              throw new Error(typeof detail === "string" ? detail : "Ошибка загрузки");
            }
            return { kind: "ok", data: json || {} };
          });
        })
        .then(function (result) {
          if (result.kind === "errors") {
            downloadBlob(result.blob, "catalog_import_errors.xlsx");
            msg.className = "wh-msg wh-msg-error";
            msg.textContent =
              "Добавлено: " +
              result.created +
              ", обновлено: " +
              result.updated +
              ". Ошибок: " +
              result.failed +
              ". Скачан файл с описанием проблем по строкам.";
            if (result.created > 0 || result.updated > 0) renderList();
            return;
          }
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent =
            "Добавлено: " +
            (result.data.created || 0) +
            ", обновлено: " +
            (result.data.updated || 0) +
            ".";
          renderList();
          setTimeout(close, 1200);
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка загрузки";
        })
        .finally(function () {
          submitBtn.disabled = false;
        });
    });
  }

  function bindListEvents(root) {
    root.querySelector("#whCatCreate").addEventListener("click", function () {
      editingId = null;
      formIsKit = false;
      kitComponents = [];
      renderForm(null, false);
    });
    root.querySelector("#whCatCreateKit").addEventListener("click", function () {
      editingId = null;
      formIsKit = true;
      kitComponents = [];
      renderForm(null, true);
    });
    root.querySelector("#whCatBulkImport").addEventListener("click", openBulkImportModal);
    root.querySelector("#whCatBulkExport").addEventListener("click", function () {
      var btn = root.querySelector("#whCatBulkExport");
      btn.disabled = true;
      btn.textContent = "Формирование…";
      fetch("/api/warehouse/catalog/products/export" + filtersQuery(), {
        credentials: "include",
      })
        .then(function (response) {
          if (!response.ok) {
            return response.text().then(function (text) {
              var message = "Не удалось выгрузить товары";
              try {
                var data = text ? JSON.parse(text) : null;
                if (data && data.detail) message = data.detail;
              } catch (e) {
                if (text) message = text;
              }
              throw new Error(message);
            });
          }
          return response.blob();
        })
        .then(function (blob) {
          downloadBlob(blob, "catalog_products.xlsx");
        })
        .catch(function (err) {
          alert(err.message || "Ошибка выгрузки");
        })
        .finally(function () {
          btn.disabled = false;
          btn.textContent = "Выгрузить Excel";
        });
    });
    root.querySelector("#whCatBarcodeImport").addEventListener("click", openBarcodeImportModal);
    var bulkDeleteBtn = root.querySelector("#whCatBulkDelete");
    if (bulkDeleteBtn) {
      bulkDeleteBtn.addEventListener("click", function () {
        bulkDeleteProducts(root);
      });
    }
    var selectAll = root.querySelector("#whCatSelectAll");
    if (selectAll) {
      selectAll.addEventListener("change", function () {
        var on = selectAll.checked;
        root.querySelectorAll(".wh-cat-select-cb").forEach(function (cb) {
          cb.checked = on;
          var id = parseInt(cb.getAttribute("data-id"), 10);
          if (!id) return;
          if (on) selectedProductIds.add(id);
          else selectedProductIds.delete(id);
        });
        selectAll.indeterminate = false;
        updateBulkDeleteButton(root);
      });
    }
    root.querySelectorAll(".wh-cat-select-cb").forEach(function (cb) {
      cb.addEventListener("click", function (e) {
        e.stopPropagation();
      });
      cb.addEventListener("change", function () {
        var id = parseInt(cb.getAttribute("data-id"), 10);
        if (!id) return;
        if (cb.checked) selectedProductIds.add(id);
        else selectedProductIds.delete(id);
        updateBulkDeleteButton(root);
        syncSelectAllCheckbox(root);
      });
    });
    root.querySelectorAll(".wh-cat-select-col").forEach(function (td) {
      td.addEventListener("click", function (e) {
        e.stopPropagation();
      });
    });
    root.querySelector("#whCatToggleFilter").addEventListener("click", function () {
      filterPanelOpen = !filterPanelOpen;
      var fp = root.querySelector("#whCatFilters");
      if (fp) fp.classList.toggle("hidden", !filterPanelOpen);
    });
    root.querySelector("#whCatApplyFilter").addEventListener("click", function () {
      listFilters = readFilterPanel(root);
      listPage = 1;
      renderList();
    });
    root.querySelector("#whCatResetFilter").addEventListener("click", function () {
      listFilters = {};
      listPage = 1;
      filterPanelOpen = false;
      renderList();
    });
    root.querySelector("#whCatQuickSearch").addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        listFilters = readFilterPanel(root);
        listPage = 1;
        renderList();
      }
    });
    var prevBtn = root.querySelector("#whCatPrevPage");
    if (prevBtn) {
      prevBtn.addEventListener("click", function () {
        if (listPage > 1) {
          listPage -= 1;
          renderList();
        }
      });
    }
    var nextBtn = root.querySelector("#whCatNextPage");
    if (nextBtn) {
      nextBtn.addEventListener("click", function () {
        listPage += 1;
        renderList();
      });
    }
    root.querySelectorAll("tbody tr[data-id]").forEach(function (tr) {
      tr.style.cursor = "pointer";
      tr.addEventListener("click", function (e) {
        if (
          e.target.closest(
            ".wh-cat-select-col, .wh-cat-select-cb, .wh-barcode-print-col, .wh-barcode-print-wrap, .wh-barcode-print-copies, .wh-barcode-print-btn, .wh-barcode-print-one"
          )
        ) {
          return;
        }
        editingId = parseInt(tr.getAttribute("data-id"), 10);
        renderForm(editingId, null);
      });
    });
  }

  function bulkDeleteProducts(root) {
    var ids = Array.from(selectedProductIds);
    if (!ids.length) return;
    if (
      !confirm(
        "Удалить выбранные товары (" +
          ids.length +
          ")? Это действие нельзя отменить."
      )
    ) {
      return;
    }
    var btn = root.querySelector("#whCatBulkDelete");
    if (btn) btn.disabled = true;
    fetchJson("/api/warehouse/catalog/products/bulk-delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: ids }),
    })
      .then(function (data) {
        var deleted = intOrZero(data.deleted);
        var failed = data.failed || [];
        var failedIds = new Set(
          failed.map(function (f) {
            return intOrZero(f.id);
          })
        );
        ids.forEach(function (id) {
          if (!failedIds.has(id)) selectedProductIds.delete(id);
        });
        if (failed.length) {
          var lines = failed
            .slice(0, 8)
            .map(function (f) {
              return "#" + f.id + ": " + (f.error || "ошибка");
            })
            .join("\n");
          if (failed.length > 8) lines += "\n…и ещё " + (failed.length - 8);
          alert(
            "Удалено: " +
              deleted +
              ". Не удалось: " +
              failed.length +
              ".\n\n" +
              lines
          );
        }
        renderList();
      })
      .catch(function (err) {
        alert(err.message || "Ошибка удаления");
        updateBulkDeleteButton(root);
      });
  }

  function intOrZero(v) {
    var n = parseInt(v, 10);
    return isNaN(n) ? 0 : n;
  }

  function barcodeRow(bc, productId, sku, name) {
    var item =
      bc && typeof bc === "object"
        ? { barcode: bc.barcode || "", label: bc.label || "", group: bc.group || "" }
        : { barcode: bc || "", label: "", group: "" };
    var printOne = productId
      ? '<input type="number" class="wh-barcode-print-copies" min="1" max="9999" placeholder="1" title="Копий" aria-label="Копий" />' +
        '<button type="button" class="wh-btn wh-btn-sm wh-barcode-print-one" data-product-id="' +
        esc(productId) +
        '" data-sku="' +
        esc(sku || "") +
        '" data-name="' +
        esc(name || "") +
        '" title="Печать штрихкода">ШК</button>'
      : "";
    return (
      '<div class="wh-crm-barcode-row">' +
      '<input type="text" class="wh-crm-barcode-group-input" value="' +
      esc(item.group || "") +
      '" placeholder="Группа (Озон)" title="Группа штрихкода" />' +
      '<input type="text" class="wh-crm-barcode-label-input" value="' +
      esc(item.label || "") +
      '" placeholder="Название (ШК ВБ)" title="Название штрихкода" />' +
      '<input type="text" class="wh-crm-barcode-input" value="' +
      esc(item.barcode || "") +
      '" placeholder="Code128" title="Штрихкод" />' +
      printOne +
      '<button type="button" class="wh-btn wh-btn-sm wh-crm-barcode-remove" title="Удалить">&times;</button></div>'
    );
  }

  function gtinRow(gtin) {
    return (
      '<div class="wh-crm-gtin-row">' +
      '<input type="text" class="wh-crm-gtin-input" value="' +
      esc(gtin || "") +
      '" placeholder="GTIN (8, 12, 13 или 14 цифр)" inputmode="numeric" />' +
      '<button type="button" class="wh-btn wh-btn-sm wh-crm-gtin-remove" title="Удалить">&times;</button></div>'
    );
  }

  function linkRow(link) {
    link = link || {};
    return (
      '<div class="wh-cat-link-row">' +
      '<input type="text" class="wh-cat-link-counterparty" value="' +
      esc(link.counterparty || "") +
      '" placeholder="Контрагент" title="Контрагент" />' +
      '<input type="text" class="wh-cat-link-sku" value="' +
      esc(link.counterparty_sku || "") +
      '" placeholder="Артикул контрагента" title="Артикул контрагента" />' +
      '<input type="text" class="wh-cat-link-url" value="' +
      esc(link.url || "") +
      '" placeholder="Ссылка на товар" title="Ссылка на товар" />' +
      '<button type="button" class="wh-btn wh-btn-sm wh-cat-link-remove" title="Удалить">&times;</button></div>'
    );
  }

  function boxRow(box) {
    box = box || {};
    var qty = box.quantity != null && box.quantity !== "" ? box.quantity : 1;
    return (
      '<div class="wh-crm-component-row wh-cat-box-row">' +
      '<input type="text" class="wh-cat-box-barcode" value="' +
      esc(box.barcode || "") +
      '" placeholder="ШК короба" title="Штрихкод короба" />' +
      '<label class="wh-crm-qty-label">Товаров в коробе ' +
      '<input type="number" class="wh-crm-component-qty wh-cat-box-qty" min="1" step="1" value="' +
      esc(qty) +
      '" /></label>' +
      '<button type="button" class="wh-btn wh-btn-sm wh-cat-box-remove" title="Удалить">&times;</button></div>'
    );
  }

  function componentRow(c) {
    c = c || {};
    var label = (c.component_name || c.name || "") + " (" + (c.component_sku || c.sku || "") + ")";
    if (c.component_is_kit || c.is_kit) label += " · комплект";
    return (
      '<div class="wh-crm-component-row" data-component-id="' + esc(c.component_product_id || c.id || "") + '">' +
      '<span class="wh-crm-component-label">' + esc(label) + "</span>" +
      '<label class="wh-crm-qty-label">Кол-во <input type="number" class="wh-crm-component-qty" min="1" value="' + esc(c.quantity || 1) + '" /></label>' +
      '<button type="button" class="wh-btn wh-btn-sm wh-crm-component-remove">&times;</button></div>'
    );
  }

  function renderForm(productId, forceKit) {
    var root = panelEl();
    root.innerHTML = "<p class=\"wh-msg\">Загрузка…</p>";
    var load = productId
      ? fetchJson("/api/warehouse/catalog/products/" + productId).then(function (d) {
          return d.product;
        })
      : Promise.resolve({
          is_kit: !!forceKit,
          name: "",
          image_url: "",
          description: "",
          group_id: null,
          country: "",
          sku: "",
          code: "",
          external_code: "",
          unit_id: defaultUnitId(),
          weight: "",
          width_mm: "",
          height_mm: "",
          length_mm: "",
          volume: "",
          volume_manual: false,
          marking_type_id: defaultMarkingId(),
          has_shelf_life: false,
          shelf_life_years: 0,
          flammable: false,
          barcodes: [],
          gtins: [],
          boxes: [],
          links: [],
          tnved: "",
          okpd2: "",
          components: [],
        });
    load
      .then(function (p) {
        formIsKit = forceKit !== null ? !!forceKit : !!p.is_kit;
        kitComponents = (p.components || []).slice();
        var barcodesHtml = (p.barcodes || [])
          .map(function (bc) {
            return barcodeRow(bc, productId, p.sku, p.name);
          })
          .join("");
        var gtinsHtml = (p.gtins || [])
          .map(function (gtin) {
            return gtinRow(gtin);
          })
          .join("");
        var boxesHtml = (p.boxes || [])
          .map(function (box) {
            return boxRow(box);
          })
          .join("");
        var linksHtml = (p.links || [])
          .map(function (link) {
            return linkRow(link);
          })
          .join("");
        var componentsHtml = kitComponents.map(componentRow).join("");
        var pricesList =
          p.prices && p.prices.length
            ? p.prices
            : (meta.price_types || []).map(function (pt) {
                return { price_type_id: pt.id, price_type_name: pt.name, price: null };
              });
        var volumeValue = p.volume_manual ? p.volume || "" : "";
        var volumePlaceholder = p.volume_manual
          ? "Указан вручную"
          : p.volume
            ? "≈ " + p.volume + " л"
            : "Считается из габаритов (л)";
        var pricesHtml = renderProductPriceFields(pricesList);
        var kitSectionNum = "7";
        root.innerHTML =
          '<div class="wh-crm-form-toolbar">' +
          '<button type="button" class="wh-btn" id="whCatBackList">&larr; К списку</button>' +
          (productId
            ? '<button type="button" class="wh-btn wh-btn-danger" id="whCatDelete">Удалить</button>'
            : "") +
          '<button type="button" class="wh-btn wh-btn-primary" id="whCatSave">Сохранить</button>' +
          "</div>" +
          '<p class="wh-msg" id="whCatFormMsg"></p>' +
          (formIsKit ? '<p class="wh-msg"><span class="wh-badge wh-badge-admin">Комплект</span></p>' : "") +
          '<section class="wh-crm-section"><h4 class="wh-crm-section-title">1. Общие данные</h4>' +
          '<div class="wh-form-row">' +
          '<div class="wh-form-wide"><label>Название</label><input type="text" id="whPrName" value="' + esc(p.name) + '" /></div>' +
          '<div class="wh-form-wide"><label>Изображение (ссылка)</label><input type="text" id="whPrImage" value="' + esc(p.image_url) + '" /></div>' +
          '<div class="wh-form-wide"><label>Описание</label><textarea id="whPrDesc" class="wh-product-desc" rows="6">' +
          esc(p.description) +
          "</textarea>" +
          (productId
            ? '<div class="wh-desc-push">' +
              '<p class="wh-muted">Отправить это описание в карточку маркетплейса. Артикул должен совпадать с карточкой площадки.</p>' +
              '<div class="wh-desc-push-btns" id="whPrDescPush">' +
              '<button type="button" class="wh-btn wh-btn-sm" data-desc-push="wildberries">Wildberries</button>' +
              '<button type="button" class="wh-btn wh-btn-sm" data-desc-push="ozon">Ozon</button>' +
              '<button type="button" class="wh-btn wh-btn-sm" data-desc-push="yandex">Яндекс Маркет</button>' +
              '<button type="button" class="wh-btn wh-btn-sm wh-btn-primary" data-desc-push="all">На все</button>' +
              "</div></div>"
            : "") +
          "</div>" +
          '<div><label>Группа</label><select id="whPrGroup" data-prev="' + esc(p.group_id || "") + '">' + buildSelectOptions(meta.groups, p.group_id) + "</select></div>" +
          '<div><label>Страна</label><input type="text" id="whPrCountry" value="' + esc(p.country) + '" /></div>' +
          '<div><label>Артикул</label><input type="text" id="whPrSku" value="' + esc(p.sku) + '" /></div>' +
          '<div><label>ТН ВЭД</label><input type="text" id="whPrTnved" value="' + esc(p.tnved || "") + '" placeholder="10 цифр" inputmode="numeric" /></div>' +
          '<div><label>ОКПД 2</label><input type="text" id="whPrOkpd2" value="' + esc(p.okpd2 || "") + '" placeholder="XX.XX.XX.XXX" /></div>' +
          '<div><label>Код</label><div class="wh-form-input-with-btn">' +
          '<input type="text" id="whPrCode" value="' + esc(p.code) + '" />' +
          '<button type="button" class="wh-btn wh-btn-sm" id="whPrGenCode" title="Сгенерировать уникальный код">↻</button></div></div>' +
          '<div><label>Внешний код</label><input type="text" id="whPrExtCode" value="' + esc(p.external_code) + '" /></div>' +
          '<div><label>Единица измерения</label><select id="whPrUnit" data-prev="' + esc(p.unit_id || "") + '">' + buildSelectOptions(meta.units, p.unit_id) + "</select></div>" +
          '<div><label>Вес</label><input type="text" id="whPrWeight" value="' + esc(p.weight) + '" /></div>' +
          '<div><label>Ширина, мм</label><input type="text" id="whPrWidth" value="' + esc(p.width_mm) + '" inputmode="decimal" /></div>' +
          '<div><label>Высота, мм</label><input type="text" id="whPrHeight" value="' + esc(p.height_mm) + '" inputmode="decimal" /></div>' +
          '<div><label>Длина, мм</label><input type="text" id="whPrLength" value="' + esc(p.length_mm) + '" inputmode="decimal" /></div>' +
          '<div><label>Объем, л</label><input type="text" id="whPrVolume" value="' +
          esc(volumeValue) +
          '" placeholder="' +
          esc(volumePlaceholder) +
          '" inputmode="decimal" /></div>' +
          "</div>" +
          '<div class="wh-form-checks">' +
          '<label><input type="checkbox" id="whPrHasShelfLife"' +
          (p.has_shelf_life ? " checked" : "") +
          ' /> Имеет срок годности</label>' +
          '<label><input type="checkbox" id="whPrFlammable"' +
          (p.flammable ? " checked" : "") +
          ' /> Горючее</label>' +
          "</div>" +
          '<div class="wh-form-row" id="whPrShelfLifeYearsRow">' +
          '<div><label>Срок годности, лет</label><input type="number" id="whPrShelfLifeYears" min="1" step="1" value="' +
          esc(p.has_shelf_life && p.shelf_life_years ? p.shelf_life_years : "") +
          '" /></div>' +
          "</div></section>" +
          '<section class="wh-crm-section"><h4 class="wh-crm-section-title">2. Маркировка</h4>' +
          '<div class="wh-form-row"><div><label>Тип маркировки</label><select id="whPrMarking" data-prev="' + esc(p.marking_type_id || "") + '">' + buildSelectOptions(meta.marking_types, p.marking_type_id) + "</select></div></div>" +
          '<div class="wh-crm-section-head"><h4 class="wh-crm-section-title">GTIN</h4>' +
          '<button type="button" class="wh-btn wh-btn-sm wh-crm-icon-btn" id="whPrAddGtin" title="Добавить">+</button></div>' +
          '<p class="wh-muted">Нужен для Честного знака: из Data Matrix берётся GTIN и сопоставляется с карточкой. Можно несколько, 8/12/13/14 цифр.</p>' +
          '<div id="whPrGtins">' + gtinsHtml + "</div></section>" +
          '<section class="wh-crm-section"><div class="wh-crm-section-head"><h4 class="wh-crm-section-title">3. Штрихкоды (Code128)</h4>' +
          '<button type="button" class="wh-btn wh-btn-sm wh-crm-icon-btn" id="whPrAddBarcode" title="Добавить">+</button></div>' +
          '<div id="whPrBarcodes">' + barcodesHtml + "</div></section>" +
          '<section class="wh-crm-section"><div class="wh-crm-section-head"><h4 class="wh-crm-section-title">4. Короба</h4>' +
          '<button type="button" class="wh-btn wh-btn-sm wh-crm-icon-btn" id="whPrAddBox" title="Добавить">+</button></div>' +
          '<p class="wh-muted">Готовые грузоместа поставки: штрихкод короба и сколько штук товара внутри.</p>' +
          '<div id="whPrBoxes">' + boxesHtml + "</div></section>" +
          '<section class="wh-crm-section"><div class="wh-crm-section-head"><h4 class="wh-crm-section-title">5. Ссылки</h4>' +
          '<button type="button" class="wh-btn wh-btn-sm wh-crm-icon-btn" id="whPrAddLink" title="Добавить">+</button></div>' +
          '<p class="wh-muted">Площадки с этим товаром. Контрагент, артикул контрагента и ссылка необязательны.</p>' +
          '<div id="whPrLinks">' + linksHtml + "</div></section>" +
          '<section class="wh-crm-section"><h4 class="wh-crm-section-title">6. Цены</h4>' +
          '<div class="wh-form-row wh-cat-prices-row">' + pricesHtml + "</div></section>" +
          (formIsKit
            ? '<section class="wh-crm-section" id="whPrKitSection"><div class="wh-crm-section-head">' +
              '<h4 class="wh-crm-section-title">' + kitSectionNum + '. Компоненты</h4>' +
              '<button type="button" class="wh-btn wh-btn-sm wh-crm-icon-btn" id="whPrAddComponent" title="Добавить">+</button></div>' +
              '<div id="whPrComponents">' + componentsHtml + "</div></section>"
            : "");

        bindConfigureSelect(root.querySelector("#whPrGroup"), function () {
          modalDictEditor("Группы товаров", "/api/warehouse/catalog/groups", "groups", false, function () {
            renderForm(editingId, formIsKit);
          }, { comment: true, cost: true });
        });
        bindConfigureSelect(root.querySelector("#whPrUnit"), function () {
          modalDictEditor("Единицы измерения", "/api/warehouse/catalog/units", "units", true, function () {
            renderForm(editingId, formIsKit);
          });
        });
        bindConfigureSelect(root.querySelector("#whPrMarking"), function () {
          modalDictEditor("Маркировка", "/api/warehouse/catalog/marking-types", "marking_types", true, function () {
            renderForm(editingId, formIsKit);
          });
        });
        bindVolumeHints(root);
        bindShelfLife(root);

        root.querySelector("#whCatBackList").addEventListener("click", function () {
          editingId = null;
          renderList();
        });
        root.querySelector("#whPrGenCode").addEventListener("click", function () {
          var msg = root.querySelector("#whCatFormMsg");
          msg.textContent = "";
          msg.className = "wh-msg";
          fetchJson("/api/warehouse/catalog/products/next-code")
            .then(function (data) {
              root.querySelector("#whPrCode").value = data.code || "";
            })
            .catch(function (err) {
              msg.className = "wh-msg wh-msg-error";
              msg.textContent = err.message || "Не удалось сгенерировать код";
            });
        });
        root.querySelector("#whPrAddBarcode").addEventListener("click", function () {
          root.querySelector("#whPrBarcodes").insertAdjacentHTML(
            "beforeend",
            barcodeRow({ barcode: "", label: "", group: "" }, productId, p.sku, p.name)
          );
        });
        root.querySelector("#whPrBarcodes").addEventListener("click", function (e) {
          if (e.target.classList.contains("wh-crm-barcode-remove")) {
            e.target.closest(".wh-crm-barcode-row").remove();
          }
        });
        root.querySelector("#whPrAddGtin").addEventListener("click", function () {
          root.querySelector("#whPrGtins").insertAdjacentHTML("beforeend", gtinRow(""));
        });
        root.querySelector("#whPrGtins").addEventListener("click", function (e) {
          if (e.target.classList.contains("wh-crm-gtin-remove")) {
            e.target.closest(".wh-crm-gtin-row").remove();
          }
        });
        root.querySelector("#whPrAddBox").addEventListener("click", function () {
          root.querySelector("#whPrBoxes").insertAdjacentHTML("beforeend", boxRow({ barcode: "", quantity: 1 }));
        });
        root.querySelector("#whPrBoxes").addEventListener("click", function (e) {
          if (e.target.classList.contains("wh-cat-box-remove")) {
            e.target.closest(".wh-cat-box-row").remove();
          }
        });
        root.querySelector("#whPrAddLink").addEventListener("click", function () {
          root.querySelector("#whPrLinks").insertAdjacentHTML("beforeend", linkRow({}));
        });
        root.querySelector("#whPrLinks").addEventListener("click", function (e) {
          if (e.target.classList.contains("wh-cat-link-remove")) {
            e.target.closest(".wh-cat-link-row").remove();
          }
        });
        if (formIsKit) {
          root.querySelector("#whPrAddComponent").addEventListener("click", openComponentPicker);
          root.querySelector("#whPrComponents").addEventListener("click", function (e) {
            if (e.target.classList.contains("wh-crm-component-remove")) {
              e.target.closest(".wh-crm-component-row").remove();
            }
          });
        }
        var descEl = root.querySelector("#whPrDesc");
        function fitProductDesc() {
          if (!descEl) return;
          descEl.style.height = "auto";
          var next = Math.max(descEl.scrollHeight, 120);
          var cap = Math.round(window.innerHeight * 0.7);
          descEl.style.height = Math.min(next, cap) + "px";
          descEl.style.overflowY = next > cap ? "auto" : "hidden";
        }
        fitProductDesc();
        descEl.addEventListener("input", fitProductDesc);
        var pushBox = root.querySelector("#whPrDescPush");
        if (pushBox) {
          pushBox.addEventListener("click", function (e) {
            var btn = e.target.closest("[data-desc-push]");
            if (!btn || !pushBox.contains(btn)) return;
            pushProductDescription(root, productId, p.sku, btn.getAttribute("data-desc-push"));
          });
        }
        root.querySelector("#whCatSave").addEventListener("click", function () {
          saveProduct(root, productId);
        });
        if (productId) {
          root.querySelector("#whCatDelete").addEventListener("click", function () {
            deleteProduct(root, productId, p);
          });
        }
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function openComponentPicker() {
    var exclude = editingId ? "&exclude_id=" + encodeURIComponent(editingId) : "";
    openModal(
      "Добавить компонент",
      '<input type="search" id="whPickerSearch" class="wh-crm-search" placeholder="Поиск по названию, артикулу…" />' +
        '<div id="whPickerList" class="wh-picker-list"><p class="wh-msg">Загрузка…</p></div>',
      function (backdrop, close) {
        close();
      }
    );
    var backdrop = document.querySelector(".wh-modal-backdrop:last-of-type");
    if (!backdrop) return;
    backdrop.querySelector(".wh-modal-save").textContent = "Закрыть";
    backdrop.querySelector(".wh-modal-save").addEventListener("click", function () {
      backdrop.remove();
    });

    function loadPicker(q) {
      var url = "/api/warehouse/catalog/products/picker?q=" + encodeURIComponent(q || "") + exclude;
      fetchJson(url).then(function (data) {
        var list = backdrop.querySelector("#whPickerList");
        var products = data.products || [];
        if (!products.length) {
          list.innerHTML = '<p class="wh-msg">Ничего не найдено.</p>';
          return;
        }
        list.innerHTML = products
          .map(function (p) {
            var tag = p.is_kit ? ' <span class="wh-badge wh-badge-admin">комплект</span>' : "";
            return (
              '<button type="button" class="wh-picker-item" data-pick-id="' +
              esc(p.id) +
              '">' +
              esc(p.name) +
              " · " +
              esc(p.sku) +
              tag +
              "</button>"
            );
          })
          .join("");
        list.querySelectorAll(".wh-picker-item").forEach(function (btn) {
          btn.addEventListener("click", function () {
            var id = parseInt(btn.getAttribute("data-pick-id"), 10);
            var picked = null;
            for (var i = 0; i < products.length; i++) {
              if (products[i].id === id) {
                picked = products[i];
                break;
              }
            }
            if (!picked) return;
            var wrap = document.getElementById("whPrComponents");
            if (!wrap) return;
            if (wrap.querySelector('[data-component-id="' + id + '"]')) {
              alert("Этот товар уже в составе комплекта");
              return;
            }
            wrap.insertAdjacentHTML(
              "beforeend",
              componentRow({
                component_product_id: picked.id,
                component_name: picked.name,
                component_sku: picked.sku,
                component_is_kit: picked.is_kit,
                quantity: 1,
              })
            );
            backdrop.remove();
          });
        });
      });
    }

    loadPicker("");
    var search = backdrop.querySelector("#whPickerSearch");
    var timer = null;
    search.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        loadPicker(search.value.trim());
      }, 250);
    });
  }

  function collectForm(root) {
    var barcodes = [];
    root.querySelectorAll(".wh-crm-barcode-row").forEach(function (row) {
      var code = row.querySelector(".wh-crm-barcode-input").value.trim();
      if (!code) return;
      var label = row.querySelector(".wh-crm-barcode-label-input").value.trim();
      var group = row.querySelector(".wh-crm-barcode-group-input").value.trim();
      barcodes.push({ barcode: code, label: label, group: group });
    });
    var gtins = [];
    root.querySelectorAll("#whPrGtins .wh-crm-gtin-input").forEach(function (inp) {
      var gtin = inp.value.trim();
      if (gtin) gtins.push(gtin);
    });
    var boxes = [];
    root.querySelectorAll(".wh-cat-box-row").forEach(function (row) {
      var codeEl = row.querySelector(".wh-cat-box-barcode");
      var qtyEl = row.querySelector(".wh-cat-box-qty");
      var code = codeEl ? String(codeEl.value || "").trim() : "";
      if (!code) return;
      var qty = parseInt(qtyEl ? qtyEl.value : "1", 10);
      boxes.push({ barcode: code, quantity: qty > 0 ? qty : 1 });
    });
    var links = [];
    root.querySelectorAll(".wh-cat-link-row").forEach(function (row) {
      var counterparty = row.querySelector(".wh-cat-link-counterparty").value.trim();
      var counterpartySku = row.querySelector(".wh-cat-link-sku").value.trim();
      var url = row.querySelector(".wh-cat-link-url").value.trim();
      if (!counterparty && !counterpartySku && !url) return;
      links.push({
        counterparty: counterparty,
        counterparty_sku: counterpartySku,
        url: url,
      });
    });
    var components = [];
    if (formIsKit) {
      root.querySelectorAll("#whPrComponents .wh-crm-component-row").forEach(function (row) {
        var id = parseInt(row.getAttribute("data-component-id"), 10);
        var qty = parseInt(row.querySelector(".wh-crm-component-qty").value, 10) || 1;
        if (id) components.push({ component_product_id: id, quantity: Math.max(1, qty) });
      });
    }
    return {
      is_kit: formIsKit,
      name: root.querySelector("#whPrName").value.trim(),
      image_url: root.querySelector("#whPrImage").value.trim(),
      description: root.querySelector("#whPrDesc").value.trim(),
      group_id: root.querySelector("#whPrGroup").value || null,
      country: root.querySelector("#whPrCountry").value.trim(),
      sku: root.querySelector("#whPrSku").value.trim(),
      code: root.querySelector("#whPrCode").value.trim(),
      external_code: root.querySelector("#whPrExtCode").value.trim(),
      tnved: root.querySelector("#whPrTnved").value.trim(),
      okpd2: ((root.querySelector("#whPrOkpd2") || {}).value || "").trim(),
      unit_id: root.querySelector("#whPrUnit").value || null,
      weight: root.querySelector("#whPrWeight").value.trim(),
      width_mm: root.querySelector("#whPrWidth").value.trim(),
      height_mm: root.querySelector("#whPrHeight").value.trim(),
      length_mm: root.querySelector("#whPrLength").value.trim(),
      volume: root.querySelector("#whPrVolume").value.trim(),
      marking_type_id: root.querySelector("#whPrMarking").value || null,
      has_shelf_life: !!(root.querySelector("#whPrHasShelfLife") && root.querySelector("#whPrHasShelfLife").checked),
      flammable: !!(root.querySelector("#whPrFlammable") && root.querySelector("#whPrFlammable").checked),
      shelf_life_years: parseInt((root.querySelector("#whPrShelfLifeYears") || {}).value || "0", 10) || 0,
      barcodes: barcodes,
      gtins: gtins,
      boxes: boxes,
      links: links,
      components: components,
      prices: (meta.price_types || []).map(function (pt) {
        var inp = root.querySelector('[data-price-type-id="' + pt.id + '"]');
        return {
          price_type_id: pt.id,
          price: inp ? inp.value.trim() : "",
        };
      }),
    };
  }

  function pushProductDescription(root, productId, savedSku, target) {
    var msg = root.querySelector("#whCatFormMsg");
    msg.textContent = "";
    msg.className = "wh-msg";
    var skuNow = root.querySelector("#whPrSku").value.trim();
    if (skuNow !== String(savedSku || "").trim()) {
      msg.className = "wh-msg wh-msg-error";
      msg.textContent = "Сначала сохраните карточку: артикул изменён.";
      return;
    }
    var description = root.querySelector("#whPrDesc").value.trim();
    if (!description) {
      msg.className = "wh-msg wh-msg-error";
      msg.textContent = "Описание пустое.";
      return;
    }
    var marketplaces = target === "all" ? ["wildberries", "ozon", "yandex"] : [target];
    var buttons = root.querySelectorAll("#whPrDescPush button");
    buttons.forEach(function (button) {
      button.disabled = true;
    });
    msg.textContent = "Отправка описания…";
    fetchJson("/api/warehouse/catalog/products/" + productId + "/description/push", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ marketplaces: marketplaces, description: description }),
    })
      .then(function (data) {
        var lines = (data.results || []).map(function (item) {
          return (item.title || item.marketplace) + ": " + (item.detail || (item.ok ? "готово" : "ошибка"));
        });
        var failed = (data.results || []).some(function (item) {
          return !item.ok;
        });
        msg.className = failed ? "wh-msg wh-msg-error" : "wh-msg wh-msg-ok";
        msg.textContent = lines.join(" · ");
      })
      .catch(function (err) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = err.message || "Не удалось отправить описание";
      })
      .then(function () {
        buttons.forEach(function (button) {
          button.disabled = false;
        });
      });
  }

  function saveProduct(root, productId) {
    var msg = root.querySelector("#whCatFormMsg");
    msg.textContent = "";
    msg.className = "wh-msg";
    var body = collectForm(root);
    var req = productId
      ? fetchJson("/api/warehouse/catalog/products/" + productId, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        })
      : fetchJson("/api/warehouse/catalog/products", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
    req
      .then(function () {
        msg.className = "wh-msg wh-msg-ok";
        msg.textContent = "Сохранено.";
        if (!productId) {
          editingId = null;
          renderList();
        }
      })
      .catch(function (err) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = err.message || "Ошибка сохранения";
      });
  }

  function deleteProduct(root, productId, p) {
    var label = (p.name || "товар") + (p.sku ? " («" + p.sku + "»)" : "");
    if (!confirm("Удалить " + label + "? Это действие нельзя отменить.")) return;
    var msg = root.querySelector("#whCatFormMsg");
    msg.textContent = "";
    msg.className = "wh-msg";
    fetchJson("/api/warehouse/catalog/products/" + productId, { method: "DELETE" })
      .then(function () {
        editingId = null;
        renderList();
      })
      .catch(function (err) {
        msg.className = "wh-msg wh-msg-error";
        msg.textContent = err.message || "Ошибка удаления";
      });
  }

  function renderPriceTypeList(root) {
    var types = meta.price_types || [];
    if (!types.length) {
      root.querySelector("#whPtListWrap").innerHTML =
        '<p class="wh-msg">Нет видов цен. Добавьте первый.</p>';
      return;
    }
    var rows = types
      .map(function (pt) {
        var delBtn = pt.is_default
          ? '<span class="wh-muted wh-cat-pt-default">по умолчанию</span>'
          : '<button type="button" class="wh-btn wh-btn-sm wh-cat-pt-remove" data-id="' + esc(pt.id) + '">Удалить</button>';
        var exportBtn = pt.id
          ? '<button type="button" class="wh-btn wh-btn-sm wh-cat-pt-export" data-id="' +
            esc(pt.id) +
            '" data-name="' +
            esc(pt.name) +
            '">Выгрузить</button>'
          : "";
        return (
          '<tr class="wh-cat-pt-row" data-id="' + esc(pt.id) + '">' +
          '<td class="wh-cat-pt-name-cell">' +
          '<input type="text" class="wh-cat-pt-name" value="' + esc(pt.name) + '" data-id="' + esc(pt.id) + '" />' +
          "</td>" +
          '<td><label class="wh-cat-pt-cost"><input type="checkbox" class="wh-cat-pt-is-cost" data-id="' +
          esc(pt.id) +
          '"' +
          (pt.is_cost ? " checked" : "") +
          " /> себестоимость</label></td>" +
          '<td class="wh-cat-pt-actions">' + exportBtn + " " + delBtn + "</td></tr>"
        );
      })
      .join("");
    root.querySelector("#whPtListWrap").innerHTML =
      '<table class="wh-employees-table wh-crm-table wh-cat-pt-table"><thead><tr>' +
      "<th>Название</th><th></th><th></th></tr></thead><tbody>" + rows + "</tbody></table>";
    root.querySelectorAll(".wh-cat-pt-row").forEach(function (tr) {
      tr.addEventListener("click", function (e) {
        if (e.target.closest("input, button")) return;
        var id = parseInt(tr.getAttribute("data-id"), 10);
        if (!id) {
          alert("Сначала сохраните названия видов цен.");
          return;
        }
        var pt = null;
        for (var i = 0; i < types.length; i++) {
          if (types[i].id === id) {
            pt = types[i];
            break;
          }
        }
        if (pt) openPriceTypeProductsModal(pt);
      });
    });
    root.querySelectorAll(".wh-cat-pt-is-cost").forEach(function (cb) {
      cb.addEventListener("change", function () {
        if (!cb.checked) return;
        root.querySelectorAll(".wh-cat-pt-is-cost").forEach(function (other) {
          if (other !== cb) other.checked = false;
        });
      });
    });
    root.querySelectorAll(".wh-cat-pt-export").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var id = btn.getAttribute("data-id");
        var name = btn.getAttribute("data-name") || "prices";
        if (!id) {
          alert("Сначала сохраните названия видов цен.");
          return;
        }
        exportPriceType(id, name, btn);
      });
    });
    root.querySelectorAll(".wh-cat-pt-remove").forEach(function (btn) {
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        var id = btn.getAttribute("data-id");
        meta.price_types = meta.price_types.filter(function (p) {
          return String(p.id) !== String(id);
        });
        renderPriceTypeList(root);
      });
    });
  }

  function exportPriceType(priceTypeId, priceTypeName, btn) {
    var prevText = btn ? btn.textContent : "";
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Выгрузка…";
    }
    var safeName = String(priceTypeName || "prices")
      .replace(/[^\w\-а-яА-ЯёЁ]+/gi, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 60) || "prices";
    fetch("/api/warehouse/catalog/price-types/" + encodeURIComponent(priceTypeId) + "/export", {
      credentials: "include",
    })
      .then(function (response) {
        if (!response.ok) {
          return response.text().then(function (text) {
            var message = "Не удалось выгрузить вид цен";
            try {
              var data = text ? JSON.parse(text) : null;
              if (data && data.detail) message = data.detail;
            } catch (e) {
              if (text) message = text;
            }
            throw new Error(message);
          });
        }
        return response.blob();
      })
      .then(function (blob) {
        downloadBlob(blob, "price_type_" + safeName + ".xlsx");
      })
      .catch(function (err) {
        alert(err.message || "Ошибка выгрузки");
      })
      .finally(function () {
        if (btn) {
          btn.disabled = false;
          btn.textContent = prevText || "Выгрузить";
        }
      });
  }

  function savePriceTypeNames(root) {
    var msg = root.querySelector("#whPtMsg");
    msg.textContent = "";
    msg.className = "wh-msg";
    var items = [];
    root.querySelectorAll(".wh-cat-pt-name").forEach(function (inp) {
      var name = inp.value.trim();
      if (!name) return;
      var item = { name: name };
      var id = inp.getAttribute("data-id");
      if (id) item.id = parseInt(id, 10);
      var row = inp.closest("tr");
      var cost = row ? row.querySelector(".wh-cat-pt-is-cost") : null;
      item.is_cost = !!(cost && cost.checked);
      items.push(item);
    });
    return fetchJson("/api/warehouse/crm/price-types", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ items: items }),
    }).then(function (data) {
      meta.price_types = data.price_types || [];
      msg.className = "wh-msg wh-msg-ok";
      msg.textContent = "Сохранено.";
      renderPriceTypeList(root);
    });
  }

  function openPriceTypeProductsModal(priceType) {
    var backdrop = document.createElement("div");
    backdrop.className = "wh-modal-backdrop";
    backdrop.innerHTML =
      '<div class="wh-modal wh-modal-wide wh-modal-tall" role="dialog">' +
      '<div class="wh-modal-header"><h3>' + esc(priceType.name) + " — цены товаров</h3>" +
      '<button type="button" class="wh-modal-close" aria-label="Закрыть">&times;</button></div>' +
      '<div class="wh-modal-body">' +
      '<input type="search" id="whPtModalSearch" class="wh-crm-search" placeholder="Поиск по названию, артикулу…" />' +
      '<div id="whPtModalList"><p class="wh-msg">Загрузка…</p></div>' +
      '<p class="wh-msg" id="whPtModalMsg"></p></div>' +
      '<div class="wh-modal-footer">' +
      '<button type="button" class="wh-btn" id="whPtModalExport">Выгрузить Excel</button>' +
      '<button type="button" class="wh-btn wh-btn-primary" id="whPtModalSave">Сохранить</button>' +
      '<button type="button" class="wh-btn wh-modal-cancel">Отмена</button></div></div>';
    document.body.appendChild(backdrop);

    function close() {
      backdrop.remove();
    }

    backdrop.querySelector(".wh-modal-close").addEventListener("click", close);
    backdrop.querySelector(".wh-modal-cancel").addEventListener("click", close);
    backdrop.addEventListener("click", function (e) {
      if (e.target === backdrop) close();
    });
    backdrop.querySelector("#whPtModalExport").addEventListener("click", function () {
      exportPriceType(priceType.id, priceType.name, backdrop.querySelector("#whPtModalExport"));
    });

    function renderModalTable(products) {
      if (!products.length) {
        backdrop.querySelector("#whPtModalList").innerHTML = '<p class="wh-msg">Товары не найдены.</p>';
        return;
      }
      var rows = products
        .map(function (p) {
          return (
            "<tr>" +
            productThumbCell(p.image_url) +
            "<td><code>" + esc(p.sku) + "</code></td>" +
            "<td>" + esc(p.name) + (p.is_kit ? ' <span class="wh-badge wh-badge-admin">комплект</span>' : "") + "</td>" +
            '<td class="wh-cat-price-cell">' +
            '<input type="text" class="wh-cat-price-input wh-cat-pt-product-price" ' +
            'data-product-id="' + esc(p.product_id) + '" value="' + esc(formatPriceInput(p.price)) + '" ' +
            'placeholder="—" inputmode="decimal" /></td></tr>'
          );
        })
        .join("");
      backdrop.querySelector("#whPtModalList").innerHTML =
        '<table class="wh-employees-table wh-crm-table"><thead><tr>' +
        "<th></th><th>Артикул</th><th>Название</th><th>Цена</th></tr></thead><tbody>" +
        rows + "</tbody></table>";
    }

    function loadProducts(q) {
      var url =
        "/api/warehouse/catalog/price-types/" +
        encodeURIComponent(priceType.id) +
        "/products?q=" +
        encodeURIComponent(q || "");
      return fetchJson(url).then(function (data) {
        renderModalTable(data.products || []);
      });
    }

    loadProducts("").catch(function (err) {
      backdrop.querySelector("#whPtModalList").innerHTML =
        '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
    });

    var search = backdrop.querySelector("#whPtModalSearch");
    var timer = null;
    search.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () {
        loadProducts(search.value.trim()).catch(function (err) {
          backdrop.querySelector("#whPtModalMsg").className = "wh-msg wh-msg-error";
          backdrop.querySelector("#whPtModalMsg").textContent = err.message;
        });
      }, 250);
    });

    backdrop.querySelector("#whPtModalSave").addEventListener("click", function () {
      var msg = backdrop.querySelector("#whPtModalMsg");
      msg.textContent = "";
      msg.className = "wh-msg";
      var items = [];
      backdrop.querySelectorAll(".wh-cat-pt-product-price").forEach(function (inp) {
        items.push({
          product_id: parseInt(inp.getAttribute("data-product-id"), 10),
          price: inp.value.trim(),
        });
      });
      fetchJson("/api/warehouse/catalog/price-types/" + encodeURIComponent(priceType.id) + "/prices", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: items }),
      })
        .then(function () {
          msg.className = "wh-msg wh-msg-ok";
          msg.textContent = "Цены сохранены.";
        })
        .catch(function (err) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || "Ошибка сохранения";
        });
    });
  }

  function renderPriceTypes(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML = "<p class=\"wh-msg\">Загрузка…</p>";
    loadMeta()
      .then(function () {
        root.innerHTML =
          '<div class="wh-crm-toolbar">' +
          '<button type="button" class="wh-btn wh-btn-primary" id="whPtSave">Сохранить названия</button>' +
          '<button type="button" class="wh-btn" id="whPtAdd">+ Вид цены</button>' +
          '<button type="button" class="wh-btn" id="whPtImport">Загрузка из Excel</button>' +
          "</div>" +
          '<p class="wh-muted">Нажмите на строку вида цены, чтобы открыть список товаров и задать цены.</p>' +
          '<div id="whPtListWrap"></div>' +
          '<p class="wh-msg" id="whPtMsg"></p>';
        renderPriceTypeList(root);
        root.querySelector("#whPtAdd").addEventListener("click", function () {
          meta.price_types.push({ name: "" });
          renderPriceTypeList(root);
          var inputs = root.querySelectorAll(".wh-cat-pt-name");
          if (inputs.length) inputs[inputs.length - 1].focus();
        });
        root.querySelector("#whPtImport").addEventListener("click", function () {
          openPriceTypeImportModal(root);
        });
        root.querySelector("#whPtSave").addEventListener("click", function () {
          savePriceTypeNames(root).catch(function (err) {
            var msg = root.querySelector("#whPtMsg");
            msg.className = "wh-msg wh-msg-error";
            msg.textContent = err.message;
          });
        });
      })
      .catch(function (err) {
        root.innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  function renderCatalog(tab, item) {
    preparePanel(tab, item);
    editingId = null;
    listFilters = {};
    filterPanelOpen = false;
    loadMeta()
      .then(function () {
        renderList();
      })
      .catch(function (err) {
        panelEl().innerHTML = '<p class="wh-msg wh-msg-error">' + esc(err.message) + "</p>";
      });
  }

  var productScanHistory = [];
  var productScanLast = null;
  var productScanSeq = 0;
  var productScanRefocusTimer = null;
  var productScanning = true;

  function showScanCode(raw) {
    return String(raw || "").replace(/\u001d/g, "<GS>");
  }

  function productScanThumbHtml(imageUrl) {
    var u = String(imageUrl || "").trim();
    if (!u) {
      return '<div class="wh-scan-product-thumb wh-scan-product-thumb--empty" aria-hidden="true"></div>';
    }
    return (
      '<img class="wh-scan-product-thumb" src="' +
      esc(u) +
      '" alt="" onerror="this.style.display=\'none\'" />'
    );
  }

  function productScanBarcodeList(product, scanned) {
    var items = (product && product.barcodes) || [];
    if (!items.length) return "—";
    var needle = String(scanned || "").toLowerCase();
    return items
      .map(function (row) {
        var code = row.barcode || "";
        var hit = code.toLowerCase() === needle;
        return (
          '<code class="' +
          (hit ? "wh-scan-barcode-hit" : "") +
          '">' +
          esc(code) +
          "</code>"
        );
      })
      .join(" ");
  }

  function renderProductScanResultHtml(entry) {
    if (!entry) {
      return '<p class="wh-muted">Отсканируйте штрихкод товара и нажмите Enter.</p>';
    }
    var scanned = showScanCode(entry.barcode);
    if (!entry.product) {
      return (
        '<div class="wh-scan-product wh-scan-product--miss">' +
        "<div><strong>Товар не найден</strong>" +
        '<p class="wh-muted">Штрихкод <code>' +
        esc(scanned) +
        "</code> в каталоге не найден.</p></div></div>"
      );
    }
    var p = entry.product;
    var typeLabel = p.is_kit ? "комплект" : "товар";
    return (
      '<div class="wh-scan-product">' +
      productScanThumbHtml(p.image_url) +
      '<div class="wh-scan-product-body">' +
      "<h3 class=\"wh-scan-product-name\">" +
      esc(p.name || "Без названия") +
      "</h3>" +
      '<dl class="wh-scan-product-dl">' +
      "<dt>Тип</dt><dd>" +
      esc(typeLabel) +
      "</dd>" +
      "<dt>Артикул</dt><dd><code>" +
      esc(p.sku || "") +
      "</code></dd>" +
      "<dt>Код</dt><dd><code>" +
      esc(p.code || "") +
      "</code></dd>" +
      "<dt>Группа</dt><dd>" +
      esc(p.group_name || "—") +
      "</dd>" +
      "<dt>Ед.</dt><dd>" +
      esc(p.unit_name || "—") +
      "</dd>" +
      "<dt>Штрихкод</dt><dd>" +
      productScanBarcodeList(p, entry.barcode) +
      "</dd>" +
      "</dl></div></div>"
    );
  }

  function renderProductScanHistory(root) {
    var box = root.querySelector("#whProductScanHistory");
    if (!box) return;
    if (!productScanHistory.length) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML =
      '<h4 class="wh-crm-section-title">Последние сканы</h4>' +
      '<ul class="wh-marking-scan-list">' +
      productScanHistory
        .map(function (entry, idx) {
          var label = entry.product
            ? esc(entry.product.name || "") +
              " · <code>" +
              esc(entry.product.sku || "") +
              "</code>"
            : "не найден";
          return (
            '<li class="wh-marking-scan-item">' +
            '<span class="wh-marking-scan-idx">' +
            (idx + 1) +
            ".</span>" +
            '<span class="wh-marking-scan-code"><code>' +
            esc(showScanCode(entry.barcode)) +
            "</code> — " +
            label +
            "</span></li>"
          );
        })
        .join("") +
      "</ul>";
  }

  function setProductScanning(root, on) {
    productScanning = !!on;
    var input = root.querySelector("#whProductScanInput");
    var stopBtn = root.querySelector("#whProductScanStop");
    var resumeBtn = root.querySelector("#whProductScanResume");
    var status = root.querySelector("#whProductScanStatus");
    if (!input) return;
    input.disabled = !productScanning;
    if (stopBtn) stopBtn.hidden = !productScanning;
    if (resumeBtn) resumeBtn.hidden = productScanning;
    if (status) {
      status.textContent = productScanning
        ? "Сканирование включено: ввод → Enter."
        : "Сканирование остановлено.";
    }
    if (productScanning) {
      setTimeout(function () {
        input.focus();
      }, 0);
    } else {
      input.blur();
    }
  }

  function lookupProductBarcode(root, raw) {
    var msg = root.querySelector("#whProductScanMsg");
    var remap = shell().remapJcukenToQwerty;
    var value = remap ? remap(String(raw || "").trim()) : String(raw || "").trim();
    if (msg) {
      msg.className = "wh-msg";
      msg.textContent = "";
    }
    if (!value) return;
    var seq = ++productScanSeq;
    if (msg) msg.textContent = "Ищем…";
    fetchJson(
      "/api/warehouse/catalog/products/by-barcode?barcode=" + encodeURIComponent(value)
    )
      .then(function (data) {
        if (seq !== productScanSeq) return;
        productScanLast = {
          barcode: (data && data.barcode) || value,
          product: (data && data.product) || null,
        };
        productScanHistory.unshift(productScanLast);
        if (productScanHistory.length > 20) productScanHistory.length = 20;
        var resultEl = root.querySelector("#whProductScanResult");
        if (resultEl) resultEl.innerHTML = renderProductScanResultHtml(productScanLast);
        if (msg) {
          msg.className = productScanLast.product ? "wh-msg wh-msg-ok" : "wh-msg wh-msg-error";
          msg.textContent = productScanLast.product
            ? "Товар найден."
            : "Товар с таким штрихкодом не найден.";
        }
        renderProductScanHistory(root);
      })
      .catch(function (err) {
        if (seq !== productScanSeq) return;
        if (msg) {
          msg.className = "wh-msg wh-msg-error";
          msg.textContent = err.message || String(err);
        }
      })
      .then(function () {
        if (!productScanning) return;
        var input = root.querySelector("#whProductScanInput");
        if (input) input.focus();
      });
  }

  function renderScanner(tab, item) {
    preparePanel(tab, item);
    var root = panelEl();
    root.innerHTML =
      '<div class="wh-route-card">' +
      '<p class="wh-muted">Поиск только по штрихкоду товара. Отсканируйте ШК в поле ниже.</p>' +
      '<div class="wh-crm-toolbar"><span class="wh-muted" id="whProductScanStatus"></span></div>' +
      '<label class="wh-marking-scan-label">Штрихкод' +
      '<input type="text" id="whProductScanInput" class="wh-marking-scan-input" autocomplete="off" spellcheck="false" placeholder="Отсканируйте или введите ШК и нажмите Enter" />' +
      "</label>" +
      '<div class="wh-tools-actions">' +
      '<button type="button" class="wh-btn" id="whProductScanStop">Остановиться</button>' +
      '<button type="button" class="wh-btn" id="whProductScanResume" hidden>Продолжить</button>' +
      "</div>" +
      '<p class="wh-msg" id="whProductScanMsg"></p>' +
      '<div id="whProductScanResult"></div>' +
      '<div id="whProductScanHistory"></div></div>';
    var resultEl = root.querySelector("#whProductScanResult");
    if (resultEl) resultEl.innerHTML = renderProductScanResultHtml(productScanLast);
    renderProductScanHistory(root);
    var input = root.querySelector("#whProductScanInput");
    input.addEventListener("keydown", function (e) {
      if (e.key !== "Enter") return;
      e.preventDefault();
      lookupProductBarcode(root, input.value);
      input.value = "";
    });
    input.addEventListener("blur", function () {
      if (!productScanning) return;
      clearTimeout(productScanRefocusTimer);
      productScanRefocusTimer = setTimeout(function () {
        if (productScanning) input.focus();
      }, 50);
    });
    root.querySelector("#whProductScanStop").addEventListener("click", function () {
      setProductScanning(root, false);
    });
    root.querySelector("#whProductScanResume").addEventListener("click", function () {
      setProductScanning(root, true);
    });
    setProductScanning(root, true);
  }

  global.WhProducts = {
    renderCatalog: renderCatalog,
    renderScanner: renderScanner,
    renderPriceTypes: renderPriceTypes,
  };
})(window);
