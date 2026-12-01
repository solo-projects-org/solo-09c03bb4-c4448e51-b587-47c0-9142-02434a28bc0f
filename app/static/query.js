/* 首页“按题库题号按需取数”：
 * - 输入题号并触发查询后才请求 /api/questions/<q>，首屏不加载整版 CSV；
 * - 一次查询返回的 version_id 锁定页面展示口径：选项、人数、卷型列、下载链接
 *   全部来自同一个已发布版本；
 * - 查题期间若有新发布，响应会带 latest_version_id，页面提示并可一键切换，
 *   不会偷偷改写当前表格与下载链接。
 */
(function () {
  "use strict";

  var card = document.getElementById("query-card");
  if (!card) return;

  var input = document.getElementById("q");
  var btn = document.getElementById("query-btn");
  var statusEl = document.getElementById("query-status");
  var resultEl = document.getElementById("result");
  var quickBtns = document.querySelectorAll("[data-quick-q]");

  var pinnedVid = card.dataset.version ? Number(card.dataset.version) : null;
  var shownVid = null;   // 当前表格实际对应的版本
  var latestVid = pinnedVid;
  var loading = false;

  var HEADER_LABELS = {
    bank_qno: "题库题号",
    bank_option: "题库选项",
    total_count: "作答总人数"
  };

  function headerLabel(h) {
    if (HEADER_LABELS[h]) return HEADER_LABELS[h];
    if (h && h.indexOf("_count", h.length - 6) !== -1) {
      return h.slice(0, h.length - 6) + " 卷人数";
    }
    return h;
  }

  function el(tag, text, cls) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }

  function setStatus(text) {
    statusEl.textContent = text || "";
  }

  function renderError(message) {
    resultEl.innerHTML = "";
    var box = el("div", message, "err");
    resultEl.appendChild(box);
  }

  function renderLoading(qno) {
    resultEl.innerHTML = "";
    resultEl.appendChild(el("p", "正在按需加载题库题号 " + qno + " 的汇总记录…", "muted"));
  }

  function syncBanner() {
    var vidEl = document.getElementById("latest-vid");
    var dlEl = document.getElementById("latest-download");
    var detailEl = document.getElementById("latest-detail");
    var hintEl = document.getElementById("new-version-hint");
    var newVidEl = document.getElementById("new-version-vid");
    if (vidEl && latestVid) vidEl.textContent = "v" + latestVid;
    if (dlEl && latestVid) dlEl.href = "/versions/" + latestVid + "/download";
    if (detailEl && latestVid) detailEl.href = "/versions/" + latestVid;
    if (newVidEl && latestVid) newVidEl.textContent = "v" + latestVid;
    if (hintEl) {
      hintEl.style.display = shownVid && latestVid > shownVid ? "inline" : "none";
    }
  }

  function renderData(d) {
    shownVid = d.version_id;
    latestVid = d.latest_version_id || d.version_id;
    resultEl.innerHTML = "";

    var meta = el("div", null, "query-meta");
    meta.appendChild(el("strong", "题库题号 " + d.bank_qno + " 的汇总（对应已发布版本 v" + d.version_id + "）"));
    var links = el("span", null, "muted");
    links.appendChild(document.createTextNode("　｜　"));
    var detailLink = el("a", "版本详情", null);
    detailLink.href = d.detail_url;
    var dlLink = el("a", "下载本版 CSV", null);
    dlLink.href = d.download_url;
    links.appendChild(detailLink);
    links.appendChild(document.createTextNode("　｜　"));
    links.appendChild(dlLink);
    meta.appendChild(links);
    resultEl.appendChild(meta);

    if (d.latest_version_id && d.latest_version_id > d.version_id) {
      var notice = el("div", null, "warn");
      notice.appendChild(document.createTextNode(
        "查询期间已有更新版本 v" + d.latest_version_id + " 发布；下表的选项、人数、卷型列与下载链接仍对应你查询时锁定的 v" +
        d.version_id + "。"
      ));
      var switchBtn = el("button", "切换到 v" + d.latest_version_id + " 查询", "mini-btn");
      switchBtn.type = "button";
      switchBtn.style.marginLeft = "8px";
      switchBtn.addEventListener("click", function () {
        pinnedVid = d.latest_version_id;
        runQuery(d.bank_qno, pinnedVid);
      });
      notice.appendChild(switchBtn);
      resultEl.appendChild(notice);
    }

    if (!d.options || d.options.length === 0) {
      resultEl.appendChild(el("p", "该题在本版没有选项记录。", "muted"));
      syncBanner();
      return;
    }

    var table = el("table", null, "query-table");
    var thead = document.createElement("thead");
    var headRow = document.createElement("tr");
    d.columns.forEach(function (h) {
      headRow.appendChild(el("th", headerLabel(h)));
    });
    thead.appendChild(headRow);
    table.appendChild(thead);

    var tbody = document.createElement("tbody");
    d.rows.forEach(function (row) {
      var tr = document.createElement("tr");
      row.forEach(function (cell) {
        tr.appendChild(el("td", cell));
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    resultEl.appendChild(table);

    resultEl.appendChild(el(
      "p",
      "说明：人数为题库口径汇总；卷型列中的 0 表示该卷型在本版未覆盖该选项或无人作答，" +
      "仍按本版卷型清单保留该列；无人作答的选项同样保留。",
      "muted"
    ));
    syncBanner();
  }

  function runQuery(qno, vid) {
    qno = (qno || "").trim();
    if (!qno) {
      renderError("请先输入题库题号，例如 3，再点击查询。");
      input.focus();
      return;
    }
    if (loading) return;
    loading = true;
    btn.disabled = true;
    setStatus("正在按需取数…");
    renderLoading(qno);

    var url = "/api/questions/" + encodeURIComponent(qno);
    if (vid) url += "?version=" + encodeURIComponent(vid);

    fetch(url, { headers: { "Accept": "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (j) {
          return { status: r.status, json: j };
        });
      })
      .then(function (out) {
        var j = out.json;
        if (out.status < 200 || out.status >= 300 || !j || !j.ok) {
          var msg = j && j.errors && j.errors.length ? j.errors.join("\n")
            : "查询失败：HTTP " + out.status;
          renderError(msg);
          setStatus("");
          return;
        }
        renderData(j);
        setStatus("已加载 v" + j.version_id + "：" + j.options.length +
          " 个选项、" + j.paper_types.length + " 个卷型列");
      })
      .catch(function (err) {
        renderError("请求失败：" + err);
        setStatus("");
      })
      .finally(function () {
        loading = false;
        btn.disabled = false;
      });
  }

  function doQuery() {
    runQuery(input.value, pinnedVid);
  }

  btn.addEventListener("click", doQuery);
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") {
      e.preventDefault();
      doQuery();
    }
  });
  quickBtns.forEach(function (b) {
    b.addEventListener("click", function () {
      input.value = b.dataset.quickQ || "";
      doQuery();
    });
  });

  var gotoLatest = document.getElementById("goto-latest");
  if (gotoLatest) {
    gotoLatest.addEventListener("click", function () {
      pinnedVid = latestVid;
      if (input.value.trim()) runQuery(input.value.trim(), pinnedVid);
    });
  }

  // 轻量轮询最新版本：只刷新顶部横幅与“有新版”提示，不改变当前查询结果的版本口径。
  function pollLatest() {
    fetch("/api/versions/latest", { headers: { "Accept": "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (j) {
        if (j && j.ok && j.id) {
          latestVid = j.id;
          var triggerEl = document.getElementById("latest-trigger");
          if (triggerEl) {
            triggerEl.textContent = j.trigger_type === "submission" ? "考点报送" : "更换对照表";
          }
          var timeEl = document.getElementById("latest-time");
          if (timeEl && j.created_at) timeEl.textContent = j.created_at;
          syncBanner();
        }
      })
      .catch(function () { /* 轮询失败静默，下次再试 */ });
  }
  setInterval(pollLatest, 15000);
  syncBanner();
})();
