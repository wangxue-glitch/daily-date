(function () {
  function parseCell(td) {
    if (!td) return { text: "", num: NaN };
    var text = (td.textContent || "").trim().replace(/,/g, "");
    var num = NaN;
    if (/%$/.test(text)) num = parseFloat(text);
    else if (/^-?\d+(\.\d+)?$/.test(text)) num = parseFloat(text);
    return { text: (td.textContent || "").trim().toLowerCase(), num: num };
  }

  function dataRows(tbody) {
    return Array.prototype.slice.call(tbody.querySelectorAll("tr")).filter(function (tr) {
      return !tr.classList.contains("total") && !tr.classList.contains("empty-row");
    });
  }

  function ensureEmpty(tbody, colSpan) {
    var empty = tbody.querySelector("tr.empty-row");
    if (!empty) {
      empty = document.createElement("tr");
      empty.className = "empty-row";
      empty.innerHTML = '<td colspan="' + colSpan + '">当前筛选无数据</td>';
      tbody.appendChild(empty);
    }
    return empty;
  }

  function refreshGatewayOptions(panel, table) {
    var gatewaySel = panel.querySelector('[data-filter="gateway"]');
    var countrySel = panel.querySelector('[data-filter="country"]');
    if (!gatewaySel) return;
    var country = countrySel ? countrySel.value : "all";
    var prev = gatewaySel.value || "all";
    var names = {};
    dataRows(table.tBodies[0]).forEach(function (tr) {
      var g = tr.getAttribute("data-gateway");
      if (!g) return;
      if (country !== "all" && tr.getAttribute("data-country") !== country) return;
      names[g] = true;
    });
    var sorted = Object.keys(names).sort(function (a, b) {
      return a.localeCompare(b, "zh");
    });
    gatewaySel.innerHTML = "";
    var allOpt = document.createElement("option");
    allOpt.value = "all";
    allOpt.textContent = "全部";
    gatewaySel.appendChild(allOpt);
    sorted.forEach(function (name) {
      var opt = document.createElement("option");
      opt.value = name;
      opt.textContent = name;
      gatewaySel.appendChild(opt);
    });
    gatewaySel.value = names[prev] ? prev : "all";
  }

  function applyFilter(table) {
    var panel = table.closest(".panel");
    var kindSel = panel.querySelector('[data-filter="kind"]');
    var countrySel = panel.querySelector('[data-filter="country"]');
    var gatewaySel = panel.querySelector('[data-filter="gateway"]');
    var kind = kindSel ? kindSel.value : "all";
    var country = countrySel ? countrySel.value : "all";
    var gateway = gatewaySel ? gatewaySel.value : "all";
    var tbody = table.tBodies[0];
    if (!tbody) return;
    var rows = dataRows(tbody);
    var visible = 0;
    var sums = { create: 0, success: 0, usd: 0 };
    var hasMetric = false;

    rows.forEach(function (tr) {
      var okKind = kind === "all" || tr.getAttribute("data-kind") === kind;
      var okCountry = country === "all" || tr.getAttribute("data-country") === country;
      var okGateway = gateway === "all" || tr.getAttribute("data-gateway") === gateway;
      var show = okKind && okCountry && okGateway;
      tr.hidden = !show;
      if (!show) return;
      visible += 1;
      if (tr.hasAttribute("data-create")) {
        hasMetric = true;
        sums.create += Number(tr.getAttribute("data-create") || 0);
        sums.success += Number(tr.getAttribute("data-success") || 0);
        sums.usd += Number(tr.getAttribute("data-usd") || 0);
      }
    });

    var total = tbody.querySelector("tr.total");
    if (total && hasMetric) {
      var cells = total.querySelectorAll("td.num");
      if (cells.length >= 3) {
        cells[0].textContent = sums.create.toLocaleString("en-US");
        cells[1].textContent = sums.success.toLocaleString("en-US");
        cells[2].textContent = sums.usd.toLocaleString("en-US", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        });
        if (cells[3]) {
          var rate = sums.create ? (100 * sums.success) / sums.create : 0;
          cells[3].textContent = rate.toFixed(2) + "%";
        }
      }
      var label = total.querySelector("td:first-child");
      if (label) {
        var filtered = kind !== "all" || country !== "all" || gateway !== "all";
        label.textContent = filtered ? "筛选合计" : "TOTAL";
      }
      total.hidden = visible === 0;
    }

    var colSpan = (table.tHead && table.tHead.rows[0] && table.tHead.rows[0].cells.length) || 6;
    var empty = ensureEmpty(tbody, colSpan);
    empty.hidden = visible > 0;
    applyRowPreview(table);
  }

  function visibleDataRows(tbody) {
    return dataRows(tbody).filter(function (tr) {
      return !tr.hidden;
    });
  }

  function ensureRowExpand(table) {
    var panel = table.closest(".panel");
    if (!panel) return null;
    var bar = panel.querySelector(".row-expand-bar");
    if (!bar) {
      bar = document.createElement("div");
      bar.className = "row-expand-bar";
      bar.innerHTML =
        '<button type="button" class="row-expand-btn" data-expand-rows>展开全部</button>';
      table.insertAdjacentElement("afterend", bar);
      bar.querySelector("[data-expand-rows]").addEventListener("click", function () {
        var on = table.getAttribute("data-rows-expanded") === "1";
        table.setAttribute("data-rows-expanded", on ? "0" : "1");
        applyRowPreview(table);
      });
    }
    return bar;
  }

  function applyRowPreview(table, limit) {
    limit = limit || 10;
    var tbody = table.tBodies[0];
    if (!tbody) return;
    var bar = ensureRowExpand(table);
    var btn = bar ? bar.querySelector("[data-expand-rows]") : null;
    var rows = visibleDataRows(tbody);
    var expanded = table.getAttribute("data-rows-expanded") === "1";
    rows.forEach(function (tr, i) {
      if (expanded || i < limit) tr.classList.remove("row-preview-hide");
      else tr.classList.add("row-preview-hide");
    });
    // 隐藏行若本就不在可见集，清掉 class 以免筛选后残留
    dataRows(tbody).forEach(function (tr) {
      if (tr.hidden) tr.classList.remove("row-preview-hide");
    });
    var extra = Math.max(0, rows.length - limit);
    if (!bar || !btn) return;
    if (extra <= 0) {
      bar.hidden = true;
      table.setAttribute("data-rows-expanded", "0");
      return;
    }
    bar.hidden = false;
    btn.textContent = expanded ? "收起（只看前 " + limit + " 条）" : "展开全部（另 " + extra + " 条）";
  }

  function sortTable(table, colIdx, dir) {
    var tbody = table.tBodies[0];
    if (!tbody) return;
    var rows = dataRows(tbody);
    rows.sort(function (a, b) {
      var ca = parseCell(a.cells[colIdx]);
      var cb = parseCell(b.cells[colIdx]);
      var cmp;
      if (!isNaN(ca.num) && !isNaN(cb.num)) cmp = ca.num - cb.num;
      else cmp = ca.text.localeCompare(cb.text, "zh");
      return dir === "asc" ? cmp : -cmp;
    });
    var total = tbody.querySelector("tr.total");
    var empty = tbody.querySelector("tr.empty-row");
    rows.forEach(function (tr) {
      tbody.appendChild(tr);
    });
    if (empty) tbody.appendChild(empty);
    if (total) tbody.insertBefore(total, tbody.firstChild);
    applyRowPreview(table);
  }

  function bindTable(table) {
    var panel = table.closest(".panel");
    if (!panel) return;

    refreshGatewayOptions(panel, table);
    table.setAttribute("data-rows-expanded", "0");

    panel.querySelectorAll("[data-filter]").forEach(function (sel) {
      sel.addEventListener("change", function () {
        if (sel.getAttribute("data-filter") === "country") {
          refreshGatewayOptions(panel, table);
        }
        table.setAttribute("data-rows-expanded", "0");
        applyFilter(table);
      });
    });

    var heads = table.tHead ? table.tHead.querySelectorAll("th") : [];
    heads.forEach(function (th, idx) {
      th.classList.add("sortable");
      th.setAttribute("title", "点击排序");
      th.addEventListener("click", function () {
        var cur = th.getAttribute("data-sort") || "";
        var next = cur === "desc" ? "asc" : "desc";
        heads.forEach(function (h) {
          h.removeAttribute("data-sort");
        });
        th.setAttribute("data-sort", next);
        sortTable(table, idx, next);
      });
    });

    applyFilter(table);
  }

  function showTab(id) {
    var tabs = Array.prototype.map.call(
      document.querySelectorAll(".nav a[data-tab]"),
      function (a) { return a.getAttribute("data-tab"); }
    );
    if (!tabs.length) tabs = ["g1"];
    if (tabs.indexOf(id) < 0) id = tabs[0];
    tabs.forEach(function (tid) {
      var panel = document.querySelector('[data-tab-panel="' + tid + '"]');
      var link = document.querySelector('.nav a[data-tab="' + tid + '"]');
      var on = tid === id;
      if (panel) {
        panel.hidden = !on;
        panel.classList.toggle("active", on);
      }
      if (link) link.classList.toggle("active", on);
    });
    if (window.location.hash !== "#" + id) {
      try {
        history.replaceState(null, "", "#" + id);
      } catch (e) {
        window.location.hash = id;
      }
    }
  }

  function bindTabs() {
    document.querySelectorAll(".nav a[data-tab]").forEach(function (a) {
      a.addEventListener("click", function (ev) {
        ev.preventDefault();
        showTab(a.getAttribute("data-tab"));
        window.scrollTo(0, 0);
      });
    });
    window.addEventListener("hashchange", function () {
      showTab((window.location.hash || "#g1").replace(/^#/, ""));
    });
    showTab((window.location.hash || "#g1").replace(/^#/, ""));
  }

  document.addEventListener("DOMContentLoaded", function () {
    bindTabs();
    document.querySelectorAll("table[data-interactive]").forEach(bindTable);
  });
})();
