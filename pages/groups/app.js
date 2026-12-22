(function () {
  "use strict";

  var bridge = window.AstrBotPluginPage;
  var BATCH_GROUP_LIMIT = 100;
  var groups = [];
  var selected = new Set();
  var identities = {
    bindings: { items: [], total: 0, total_pages: 1 },
    suspicious: { items: [], total: 0, total_pages: 1 },
    violations: { items: [], total: 0, total_pages: 1 }
  };
  var identityPages = { bindings: 1, suspicious: 1, violations: 1 };
  var identityRequests = { bindings: 0, suspicious: 0, violations: 0 };
  var identitiesLoaded = false;
  var identityLoadPromise;
  var identitySearchTimer;
  var loadGeneration = 0;
  var hasLoaded = false;
  var storedIdentityPageSize;
  try {
    storedIdentityPageSize = Number(window.localStorage.getItem("qqgroup-admin-identity-page-size"));
  } catch (_) {
    storedIdentityPageSize = 0;
  }
  var identityPageSize = [10, 20, 50].includes(storedIdentityPageSize)
    ? storedIdentityPageSize
    : 10;
  var violationReviewStatus = "";
  var globalKeywordConfig = { groups: [], rules: [] };
  var welcomeConfig = { groups: [], rules: [] };
  var runtimeSettings = {};
  var runtimePolicies = [];
  var runtimePolicyIndex = 0;
  var globalAiSettings = {};
  var GLOBAL_AI_FIELDS = [
    "global_ai_review_enabled", "global_ai_review_provider_id",
    "global_ai_review_fallback_provider_ids", "global_ai_review_confirm_provider_id",
    "global_ai_review_confirm_fallback_provider_ids",
    "global_ai_review_timeout_seconds", "global_ai_review_images_enabled",
    "global_ai_review_block_threshold", "global_ai_review_action",
    "global_ai_reject_reply", "global_ai_reject_at_member",
    "global_image_ocr_enabled", "global_image_ocr_provider_id",
    "global_image_ocr_timeout_seconds", "global_image_ocr_max_images"
  ];
  var bilibiliLoginKey = "";
  var bilibiliLoginTimer;
  var editingGroup;
  var toastTimer;

  function element(id) {
    return document.getElementById(id);
  }

  function unwrap(response) {
    if (response && response.ok === false) {
      throw new Error(response.message || "请求失败");
    }
    return response && Object.prototype.hasOwnProperty.call(response, "data")
      ? response.data
      : response;
  }

  function apiGet(path, params) {
    return bridge.apiGet(path, params || {}).then(unwrap);
  }

  function apiPost(path, body) {
    return bridge.apiPost(path, body).then(unwrap);
  }

  function toast(message, danger) {
    var node = element("toast");
    node.textContent = message;
    node.classList.toggle("danger", Boolean(danger));
    node.classList.add("visible");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () {
      node.classList.remove("visible");
    }, 2600);
  }

  function modeLabel(mode) {
    return {
      off: "已关闭",
      uid: "条件审核",
      conditional: "条件审核",
      native: "QQ 白名单"
    }[mode] || "配置异常";
  }

  function stateLabel(group) {
    if (group.mode === "off") {
      return group.synchronized ? "已关闭" : "待清理";
    }
    return group.synchronized ? "已应用" : "待应用";
  }

  function makeBadge(text, tone) {
    var badge = document.createElement("span");
    badge.className = "badge " + tone;
    badge.textContent = text;
    return badge;
  }

  function violationStatusLabel(status) {
    return {
      pending: "待复核",
      confirmed: "确认违规",
      false_positive: "误判"
    }[status] || "待复核";
  }

  function violationStatusTone(status) {
    return {
      pending: "amber",
      confirmed: "red",
      false_positive: "blue"
    }[status] || "neutral";
  }

  function actionButton(text, className, handler) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "text-button " + (className || "");
    button.textContent = text;
    button.addEventListener("click", handler);
    return button;
  }

  function visibleGroups() {
    var query = element("search-input").value.trim().toLocaleLowerCase();
    return groups.filter(function (group) {
      return !query || (group.group_name + " " + group.group_openid).toLocaleLowerCase().includes(query);
    });
  }

  function selectedGroupIds() {
    return groups
      .filter(function (group) { return selected.has(group.group_openid); })
      .map(function (group) { return group.group_openid; });
  }

  function updateSelectionControls(visible) {
    var visibleIds = visible.map(function (group) { return group.group_openid; });
    var visibleSelected = visibleIds.filter(function (id) { return selected.has(id); }).length;
    var selectVisible = element("select-visible");
    selectVisible.disabled = visibleIds.length === 0;
    selectVisible.checked = visibleIds.length > 0 && visibleSelected === visibleIds.length;
    selectVisible.indeterminate = visibleSelected > 0 && visibleSelected < visibleIds.length;
    element("selected-count").textContent = selected.size;
    element("batch-toolbar").hidden = selected.size === 0;
  }

  function render() {
    var visible = visibleGroups();
    var tbody = element("group-rows");
    tbody.replaceChildren();

    if (!visible.length) {
      var emptyRow = document.createElement("tr");
      var emptyCell = document.createElement("td");
      emptyCell.colSpan = 6;
      emptyCell.className = "empty";
      emptyCell.textContent = groups.length ? "没有匹配的群" : "暂无群配置，请先在群内使用 /审核设置 绑定";
      emptyRow.appendChild(emptyCell);
      tbody.appendChild(emptyRow);
      updateSelectionControls(visible);
      return;
    }

    visible.forEach(function (group) {
      var row = document.createElement("tr");
      var selectCell = document.createElement("td");
      var selectGroup = document.createElement("input");
      selectCell.className = "row-select";
      selectGroup.type = "checkbox";
      selectGroup.className = "selection-checkbox";
      selectGroup.checked = selected.has(group.group_openid);
      selectGroup.setAttribute("aria-label", "选择" + (group.group_name || group.group_openid));
      selectGroup.addEventListener("change", function () {
        if (selectGroup.checked && selected.size >= BATCH_GROUP_LIMIT) {
          selectGroup.checked = false;
          toast("单次最多选择 " + BATCH_GROUP_LIMIT + " 个群", true);
        } else if (selectGroup.checked) selected.add(group.group_openid);
        else selected.delete(group.group_openid);
        updateSelectionControls(visibleGroups());
      });
      selectCell.appendChild(selectGroup);
      var identity = document.createElement("td");
      var name = document.createElement("strong");
      var openid = document.createElement("code");
      name.textContent = group.group_name || "待获取群名称";
      openid.textContent = group.group_openid;
      identity.className = "group-identity";
      identity.append(name, openid);

      var mode = document.createElement("td");
      mode.appendChild(makeBadge(modeLabel(group.mode), group.mode === "off" ? "neutral" : "blue"));
      var bound = document.createElement("td");
      bound.appendChild(makeBadge(group.bound ? "已绑定" : "未绑定", group.bound ? "green" : "neutral"));
      var sync = document.createElement("td");
      sync.appendChild(makeBadge(stateLabel(group), group.synchronized ? "green" : "amber"));
      var actions = document.createElement("td");
      actions.className = "row-actions";
      if (group.bound) actions.appendChild(actionButton("群管", "primary", function () {
        openManagement(group.group_openid);
      }));
      actions.append(
        actionButton("编辑", "", function () { openEditor(group); }),
        actionButton("应用", "primary", function () { syncGroup(group); }),
        actionButton("移除", "danger", function () { removeGroup(group); })
      );
      row.append(selectCell, identity, mode, bound, sync, actions);
      tbody.appendChild(row);
    });
    updateSelectionControls(visible);
  }

  function groupLabel(groupOpenid) {
    var group = groups.find(function (item) { return item.group_openid === groupOpenid; });
    return group && group.group_name ? group.group_name : (groupOpenid || "未知群");
  }

  function appendUnboundGroupChoices(choices, selectedIds, knownIds, inputClass) {
    selectedIds.forEach(function (groupOpenid) {
      if (knownIds.has(groupOpenid)) return;
      var label = document.createElement("label");
      label.className = "checkbox group-choice unbound-group-choice";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      if (inputClass) checkbox.className = inputClass;
      checkbox.value = groupOpenid;
      checkbox.checked = true;
      var text = document.createElement("span");
      text.textContent = "未绑定群：" + groupOpenid;
      text.title = groupOpenid;
      label.append(checkbox, text);
      choices.appendChild(label);
    });
  }

  function recordGroupLabel(record) {
    return record && (record.group_name || record.group) || groupLabel(record && record.group_openid);
  }

  function identityText(value) {
    return value == null || value === "" ? "-" : String(value);
  }

  function identityGroups(binding) {
    var values = Array.isArray(binding.groups) ? binding.groups : [];
    var names = Array.isArray(binding.group_names) ? binding.group_names : [];
    var labels = values.map(function (value, index) {
      var id = value && typeof value === "object" ? value.group_openid : value;
      return names[index] || groupLabel(String(id || ""));
    }).filter(Boolean);
    return labels.join("、") || groupLabel(binding.last_violation_group);
  }

  function identityMembers(binding) {
    var members = binding && binding.members;
    if (!members || typeof members !== "object" || Array.isArray(members)) {
      return identityText(binding && binding.member_openid);
    }
    var names = binding.group_names_by_id && typeof binding.group_names_by_id === "object"
      ? binding.group_names_by_id : {};
    var values = Object.keys(members).map(function (groupOpenid) {
      return (names[groupOpenid] || groupLabel(groupOpenid)) + "：" + identityText(members[groupOpenid]);
    });
    return values.join("；") || identityText(binding.member_openid);
  }

  function violationActionLabel(action) {
    if (action === "record_only") return "仅记录，未撤回";
    if (action === "kick") return "已踢出";
    if (action === "recall_failed") return "撤回失败";
    return action === "recall" ? "已撤回" : identityText(action);
  }

  function renderPager(id, kind, total, totalPages) {
    var pager = element(id);
    pager.replaceChildren();
    if (!total) return;
    function pageButton(label, symbol, target) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "button secondary pager-button";
      button.textContent = symbol;
      button.title = label;
      button.setAttribute("aria-label", label);
      button.disabled = target === identityPages[kind];
      button.addEventListener("click", function () {
        identityPages[kind] = target;
        loadIdentityKind(kind);
      });
      return button;
    }
    var first = pageButton("首页", "\u00ab", 1);
    var previous = document.createElement("button");
    previous.type = "button";
    previous.className = "button secondary pager-button";
    previous.textContent = "\u2039";
    previous.title = "上一页";
    previous.setAttribute("aria-label", "上一页");
    previous.disabled = identityPages[kind] <= 1;
    previous.addEventListener("click", function () {
      identityPages[kind] -= 1;
      loadIdentityKind(kind);
    });
    var position = document.createElement("form");
    position.className = "pager-position";
    position.noValidate = true;
    var pageInput = document.createElement("input");
    pageInput.type = "number";
    pageInput.min = "1";
    pageInput.max = String(totalPages);
    pageInput.value = String(identityPages[kind]);
    pageInput.inputMode = "numeric";
    pageInput.setAttribute("aria-label", "跳转页码");
    position.append("第 ", pageInput, " / " + totalPages + " 页，共 " + total + " 条");
    position.addEventListener("submit", function (event) {
      event.preventDefault();
      var target = Math.trunc(Number(pageInput.value));
      if (!Number.isFinite(target)) target = identityPages[kind];
      target = Math.max(1, Math.min(totalPages, target));
      pageInput.value = String(target);
      if (target === identityPages[kind]) return;
      identityPages[kind] = target;
      loadIdentityKind(kind);
    });
    var next = document.createElement("button");
    next.type = "button";
    next.className = "button secondary pager-button";
    next.textContent = "\u203a";
    next.title = "下一页";
    next.setAttribute("aria-label", "下一页");
    next.disabled = identityPages[kind] >= totalPages;
    next.addEventListener("click", function () {
      identityPages[kind] += 1;
      loadIdentityKind(kind);
    });
    var last = pageButton("末页", "\u00bb", totalPages);
    pager.append(first, previous, position, next, last);
  }

  function recordField(parent, label, value, code) {
    var item = document.createElement("div");
    item.className = "identity-field";
    var title = document.createElement("span");
    title.className = "identity-field-label";
    title.textContent = label;
    var content = document.createElement(code ? "code" : "span");
    content.textContent = identityText(value);
    item.append(title, content);
    parent.appendChild(item);
  }

  function timestamp(value) {
    if (!value) return "-";
    var number = Number(value);
    var date = new Date(number > 100000000000 ? number : number * 1000);
    return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
  }

  function renderBindingList(state) {
    var list = element("binding-list");
    list.replaceChildren();
    var bindings = state.items;
    if (!bindings.length) {
      list.innerHTML = '<p class="empty">暂无匹配的 UID 身份绑定</p>';
      renderPager("binding-pager", "bindings", 0, 1);
      element("binding-count").textContent = "0 条";
      return;
    }
    bindings.forEach(function (binding) {
      var details = document.createElement("details");
      details.className = "identity-card";
      var summary = document.createElement("summary");
      summary.innerHTML = '<strong></strong><span class="identity-card-meta"></span>';
      summary.querySelector("strong").textContent = identityText(binding.username || binding.identity || binding.uid);
      summary.querySelector(".identity-card-meta").textContent =
        "UID " + identityText(binding.uid) + " · " + identityGroups(binding) +
        " · 违规 " + Number(binding.violation_count || 0) + " 次";
      var body = document.createElement("div");
      body.className = "identity-card-body";
      recordField(body, "B站 UID", binding.uid, true);
      recordField(body, "各群成员 OpenID", identityMembers(binding), true);
      recordField(body, "联合 OpenID", binding.union_openid, true);
      recordField(body, "唯一身份键", binding.identity, true);
      recordField(body, "群", identityGroups(binding));
      recordField(body, "最近违规", binding.last_violation_reason || "暂无");
      var actions = document.createElement("div");
      actions.className = "row-actions identity-card-actions";
      actions.appendChild(actionButton("解除绑定", "danger", function (event) {
        event.preventDefault();
        confirmAction("解除 UID 绑定", "确认解除 UID " + binding.uid + " 的唯一身份绑定？", function () {
          apiPost("binding-delete", { uid: String(binding.uid) })
            .then(function () { toast("UID 绑定已解除"); loadIdentityKind("bindings"); })
            .catch(function (error) { toast("解除失败：" + error.message, true); });
        });
      }));
      body.appendChild(actions);
      details.append(summary, body);
      list.appendChild(details);
    });
    element("binding-count").textContent = state.total + " 条";
    renderPager("binding-pager", "bindings", state.total, state.total_pages);
  }

  function renderSuspiciousList(state) {
    var list = element("suspicious-list");
    list.replaceChildren();
    var suspicious = state.items;
    if (!suspicious.length) {
      list.innerHTML = '<p class="empty">暂无匹配的待真人验证成员</p>';
      renderPager("suspicious-pager", "suspicious", 0, 1);
      element("suspicious-count").textContent = "0 条";
      return;
    }
    suspicious.forEach(function (member) {
      var details = document.createElement("details");
      details.className = "identity-card suspicious-card";
      var summary = document.createElement("summary");
      summary.innerHTML = '<strong></strong><span class="identity-card-meta"></span>';
      summary.querySelector("strong").textContent = identityText(member.username || member.member_openid);
      var groupName = recordGroupLabel(member);
      summary.querySelector(".identity-card-meta").textContent =
        groupName + " · " + identityText(member.reason);
      var body = document.createElement("div");
      body.className = "identity-card-body";
      recordField(body, "B站 UID", member.uid || member.bilibili_uid, true);
      recordField(body, "成员 OpenID", member.member_openid, true);
      recordField(body, "联合 OpenID", member.union_openid, true);
      recordField(body, "群", groupName);
      recordField(body, "标记原因", member.reason);
      recordField(body, "标记时间", timestamp(member.created_at));
      var actions = document.createElement("div");
      actions.className = "row-actions identity-card-actions";
      actions.appendChild(actionButton("解除标记", "danger", function (event) {
        event.preventDefault();
        confirmAction("解除可疑标记", "确认允许该成员恢复正常发言？", function () {
          apiPost("suspicious-clear", {
            group_openid: member.group_openid,
            member_openid: member.member_openid
          }).then(function () { toast("可疑标记已解除"); loadIdentityKind("suspicious"); })
            .catch(function (error) { toast("解除失败：" + error.message, true); });
        });
      }));
      body.appendChild(actions);
      details.append(summary, body);
      list.appendChild(details);
    });
    element("suspicious-count").textContent = state.total + " 条";
    renderPager("suspicious-pager", "suspicious", state.total, state.total_pages);
  }

  function renderViolationList(state) {
    var list = element("violation-list");
    list.replaceChildren();
    var records = state.items;
    if (!records.length) {
      list.innerHTML = '<p class="empty">暂无匹配的违规记录</p>';
      renderPager("violation-pager", "violations", 0, 1);
      element("violation-count").textContent = "0 条";
      return;
    }
    records.forEach(function (record) {
      var details = document.createElement("details");
      details.className = "identity-card violation-card";
      var summary = document.createElement("summary");
      summary.innerHTML = '<strong></strong><span class="identity-card-meta"></span>';
      summary.querySelector("strong").textContent = identityText(record.username || record.member_name || record.member_openid || record.uid || record.bilibili_uid);
      var summaryMeta = summary.querySelector(".identity-card-meta");
      summaryMeta.textContent =
        recordGroupLabel(record) + " · " + identityText(record.reason || record.rule || "内容审查") + " · ";
      summaryMeta.appendChild(makeBadge(
        violationStatusLabel(record.review_status),
        violationStatusTone(record.review_status)
      ));
      var body = document.createElement("div");
      body.className = "identity-card-body";
      recordField(body, "时间", timestamp(record.created_at || record.occurred_at || record.timestamp || record.at));
      recordField(body, "B站 UID", record.uid || record.bilibili_uid, true);
      recordField(body, "QQ OpenID", record.member_openid || record.qq_openid || record.openid || record.union_openid, true);
      recordField(body, "群", recordGroupLabel(record));
      recordField(body, "命中规则", record.reason || record.rule || record.category);
      recordField(body, "处理动作", violationActionLabel(record.action));
      if (record.ai_provider || record.ai_decision || record.ai_reason) {
        recordField(body, "审核模型", record.ai_provider || "-");
        recordField(
          body,
          "AI 判定",
          [record.ai_decision, record.ai_confidence == null ? "" : "置信度 " + record.ai_confidence, record.ai_reason]
            .filter(Boolean).join(" · ") || "-"
        );
      }
      if (record.ai_confirm_provider || record.ai_confirm_decision || record.ai_confirm_reason) {
        recordField(body, "确认模型", record.ai_confirm_provider || "-");
        recordField(
          body,
          "确认判定",
          [record.ai_confirm_decision, record.ai_confirm_confidence == null ? "" : "置信度 " + record.ai_confirm_confidence, record.ai_confirm_reason]
            .filter(Boolean).join(" · ") || "-"
        );
      }
      recordField(body, "消息内容", record.content || record.message || record.message_content || record.message_summary ||
        (record._summary ? "当前版本仅保存最近一次违规原因，暂无原始消息内容" : "暂无记录内容"));
      recordField(body, "复核状态", violationStatusLabel(record.review_status));
      if (Number(record.reviewed_at) > 0) {
        recordField(body, "复核时间", timestamp(record.reviewed_at));
      }
      var actions = document.createElement("div");
      actions.className = "row-actions identity-card-actions";
      if (record.member_openid && groups.some(function (g) { return g.bound && g.group_openid === record.group_openid; })) {
        actions.appendChild(actionButton("管理成员", "primary", function () {
          openManagement(record.group_openid, record.member_openid);
        }));
      }
      if (record.review_status !== "confirmed") {
        actions.appendChild(actionButton("确认违规", "danger", function (event) {
          event.preventDefault();
          reviewViolation(record, "confirmed");
        }));
      }
      if (record.review_status !== "false_positive") {
        actions.appendChild(actionButton("标记误判", "primary", function (event) {
          event.preventDefault();
          reviewViolation(record, "false_positive");
        }));
      }
      if (record.review_status !== "pending") {
        actions.appendChild(actionButton("恢复待复核", "", function (event) {
          event.preventDefault();
          reviewViolation(record, "pending");
        }));
      }
      body.appendChild(actions);
      list.appendChild(details);
      details.append(summary, body);
    });
    element("violation-count").textContent = state.total + " 条";
    renderPager("violation-pager", "violations", state.total, state.total_pages);
  }

  function reviewViolation(record, status) {
    var label = violationStatusLabel(status);
    confirmAction("更新复核状态", "确认将该记录标记为“" + label + "”？", function () {
      apiPost("violation-review", {
        record_id: record.record_id,
        review_status: status
      }).then(function () {
        toast("已标记为" + label);
        loadIdentityKind("violations");
      }).catch(function (error) {
        toast("更新复核状态失败：" + error.message, true);
      });
    });
  }

  function fillOverview(data) {
    ["total", "bound", "active", "pending"].forEach(function (key) {
      element("stat-" + key).textContent = data[key] == null ? "-" : data[key];
    });
  }

  function setView(name) {
    var enteringIdentities = name === "identities" && element("identities-view").hidden;
    viewNames.forEach(function (view) {
      var active = view === name;
      if (!active && view === "global-keywords") closeKeywordRules(element(view + "-view"));
      element(view + "-view").hidden = !active;
      element(view + "-tab").classList.toggle("active", active);
      element(view + "-tab").setAttribute("aria-selected", String(active));
      element(view + "-tab").tabIndex = active ? 0 : -1;
    });
    if (enteringIdentities) loadIdentities();
    if (name === "manage" && !element("manage-group").options.length && hasLoaded) fillManagement();
  }

  function constrainKeywordLogic(mode, logic) {
    var all = logic.querySelector('option[value="all"]');
    var exact = mode.value === "exact";
    all.disabled = exact;
    if (exact && logic.value === "all") logic.value = "any";
  }

  function closeKeywordRules(container, keep) {
    if (!container) return;
    container.querySelectorAll("details.keyword-rule-row[open]").forEach(function (rule) {
      if (rule !== keep) rule.removeAttribute("open");
    });
  }

  function bindKeywordRuleDisclosure(row, list, name, mode, enabled, isNew) {
    var summaryName = row.querySelector(".keyword-rule-summary-name");
    var summaryMatch = row.querySelector(".keyword-rule-summary-match");
    var summaryState = row.querySelector(".keyword-rule-summary-state");

    function updateSummary() {
      summaryName.textContent = name.value.trim() || "未命名规则";
      summaryMatch.textContent = row.classList.contains("welcome-rule-row")
        ? "入群欢迎"
        : (mode.value === "exact" ? "完全匹配" : "包含关键词");
      summaryState.textContent = enabled.checked ? "已启用" : "已停用";
      summaryState.classList.toggle("disabled", !enabled.checked);
    }

    name.addEventListener("input", updateSummary);
    mode.addEventListener("change", updateSummary);
    enabled.addEventListener("change", updateSummary);
    row.addEventListener("toggle", function () {
      if (row.open) closeKeywordRules(list, row);
    });
    updateSummary();
    if (isNew) {
      closeKeywordRules(list, row);
      row.open = true;
    }
  }

  function addGlobalKeywordReply(rule) {
    var list = element("global-keyword-replies");
    if (list.querySelectorAll(".global-keyword-row").length >= 100) {
      toast("最多配置 100 条全局关键词回复", true);
      return;
    }
    var empty = list.querySelector(".empty-rules");
    if (empty) empty.remove();
    var isNew = arguments.length === 0;
    var row = document.createElement("details");
    row.className = "global-keyword-row keyword-rule-row";
    row.innerHTML =
      '<summary class="keyword-rule-summary"><strong class="keyword-rule-summary-name"></strong><span class="keyword-rule-summary-meta"><span class="keyword-rule-summary-match"></span><span class="keyword-rule-summary-state"></span></span></summary>' +
      '<div class="keyword-rule-body global-keyword-body">' +
      '<label><span>规则名称</span><input class="global-rule-name" maxlength="80" required></label>' +
      '<label><span>匹配方式</span><select class="global-rule-mode"><option value="contains">包含关键词</option><option value="exact">完全匹配</option></select></label>' +
      '<label class="checkbox global-rule-enabled"><input type="checkbox"><span>启用</span></label>' +
      '<button class="text-button danger global-rule-remove" type="button">删除</button>' +
      '<label class="wide"><span>关键词</span><textarea class="global-rule-keywords" maxlength="2100" rows="3" placeholder="每行一个关键词，最多 20 个" required></textarea></label>' +
      '<label><span>关键词组合</span><select class="global-rule-logic"><option value="any">任一满足（OR）</option><option value="all">全部满足（AND）</option></select></label>' +
      '<label class="wide"><span>回复内容</span><textarea class="global-rule-content" maxlength="1000" rows="3" required></textarea></label>' +
      '</div>';
    rule = rule || {};
    var legacyKeyword = rule.keyword || "";
    row.querySelector(".global-rule-name").value = rule.name || rule.rule_name || legacyKeyword;
    row.querySelector(".global-rule-keywords").value = Array.isArray(rule.keywords)
      ? rule.keywords.join("\n")
      : (rule.keywords || legacyKeyword);
    row.querySelector(".global-rule-content").value = rule.reply || "";
    row.querySelector(".global-rule-mode").value = rule.match_type === "exact" ? "exact" : "contains";
    row.querySelector(".global-rule-logic").value =
      rule.condition_logic === "all" || rule.keyword_logic === "all" || rule.logic === "all"
        ? "all"
        : "any";
    row.querySelector(".global-rule-enabled input").checked = rule.enabled !== false;
    var globalMode = row.querySelector(".global-rule-mode");
    var globalLogic = row.querySelector(".global-rule-logic");
    constrainKeywordLogic(globalMode, globalLogic);
    globalMode.addEventListener("change", function () {
      constrainKeywordLogic(globalMode, globalLogic);
    });

    var targetValues = Array.isArray(rule.group_openids)
      ? rule.group_openids
      : String(rule.group_openids || "").split(/[\s,，;；]+/).filter(Boolean);
    var targets = new Set(targetValues.includes("*") ? [] : targetValues);
    var scope = document.createElement("fieldset");
    scope.className = "global-group-scope";
    var legend = document.createElement("legend");
    legend.textContent = "覆盖群";
    var allLabel = document.createElement("label");
    allLabel.className = "checkbox";
    var allGroups = document.createElement("input");
    allGroups.type = "checkbox";
    allGroups.className = "global-rule-all-groups";
    allGroups.checked = targets.size === 0;
    var allText = document.createElement("span");
    allText.textContent = "全部已绑定群（包含以后新增的群）";
    allLabel.append(allGroups, allText);
    scope.append(legend, allLabel);

    var choices = document.createElement("div");
    choices.className = "group-choice-grid";
    var boundGroups = Array.isArray(globalKeywordConfig.groups) ? globalKeywordConfig.groups : [];
    var knownGroupIds = new Set();
    boundGroups.forEach(function (group) {
      knownGroupIds.add(group.group_openid);
      var label = document.createElement("label");
      label.className = "checkbox group-choice";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "global-rule-group";
      checkbox.value = group.group_openid;
      checkbox.checked = targets.has(group.group_openid);
      checkbox.disabled = allGroups.checked;
      var text = document.createElement("span");
      text.textContent = group.group_name || "待获取群名称";
      text.title = group.group_openid;
      label.append(checkbox, text);
      choices.appendChild(label);
    });
    appendUnboundGroupChoices(choices, targets, knownGroupIds, "global-rule-group");
    if (boundGroups.length || targets.size) scope.appendChild(choices);
    else {
      var noGroups = document.createElement("p");
      noGroups.className = "scope-empty";
      noGroups.textContent = "暂无已绑定群";
      scope.appendChild(noGroups);
    }
    allGroups.addEventListener("change", function () {
      choices.querySelectorAll("input").forEach(function (checkbox) {
        checkbox.disabled = allGroups.checked;
      });
    });
    row.querySelector(".global-rule-remove").addEventListener("click", function () {
      row.remove();
      if (!list.querySelector(".global-keyword-row")) renderGlobalKeywordReplies([]);
    });
    row.querySelector(".global-keyword-body").appendChild(scope);
    list.appendChild(row);
    bindKeywordRuleDisclosure(
      row,
      list,
      row.querySelector(".global-rule-name"),
      globalMode,
      row.querySelector(".global-rule-enabled input"),
      isNew
    );
  }

  function renderGlobalKeywordReplies(rules) {
    var list = element("global-keyword-replies");
    list.replaceChildren();
    if (!Array.isArray(rules) || !rules.length) {
      var empty = document.createElement("p");
      empty.className = "empty-rules";
      empty.textContent = "尚未配置全局关键词回复";
      list.appendChild(empty);
      return;
    }
    rules.forEach(addGlobalKeywordReply);
  }

  function readGlobalKeywordReplies() {
    return Array.from(element("global-keyword-replies").querySelectorAll(".global-keyword-row")).map(function (row) {
      var allGroups = row.querySelector(".global-rule-all-groups").checked;
      var groupOpenids = Array.from(row.querySelectorAll(".global-rule-group:checked")).map(function (checkbox) {
        return checkbox.value;
      });
      if (!allGroups && !groupOpenids.length) throw new Error("请选择至少一个覆盖群，或选择全部已绑定群");
      return {
        name: row.querySelector(".global-rule-name").value,
        keywords: row.querySelector(".global-rule-keywords").value,
        condition_logic: row.querySelector(".global-rule-logic").value,
        reply: row.querySelector(".global-rule-content").value,
        match_type: row.querySelector(".global-rule-mode").value,
        enabled: row.querySelector(".global-rule-enabled input").checked,
        group_openids: allGroups ? [] : groupOpenids
      };
    });
  }

  function saveGlobalKeywordReplies(event) {
    event.preventDefault();
    var rules;
    try {
      rules = readGlobalKeywordReplies();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    var button = element("save-global-keyword-replies");
    button.disabled = true;
    apiPost("global-keyword-replies/save", {
      rules: rules
    })
      .then(function (saved) {
        saved = Array.isArray(saved) ? { rules: saved } : (saved || {});
        globalKeywordConfig = Object.assign({}, globalKeywordConfig, saved);
        renderGlobalKeywordReplies(globalKeywordConfig.rules);
        toast("全局关键词回复已保存");
      })
      .catch(function (error) { toast("保存失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function addWelcomeRule(rule) {
    var list = element("welcome-rules");
    if (list.querySelectorAll(".welcome-rule-row").length >= 100) {
      toast("最多配置 100 条入群欢迎规则", true);
      return;
    }
    var empty = list.querySelector(".empty-rules");
    if (empty) empty.remove();
    var isNew = arguments.length === 0;
    rule = rule || {};
    var row = document.createElement("details");
    row.className = "welcome-rule-row keyword-rule-row";
    row.innerHTML =
      '<summary class="keyword-rule-summary"><strong class="keyword-rule-summary-name"></strong><span class="keyword-rule-summary-meta"><span class="keyword-rule-summary-match"></span><span class="keyword-rule-summary-state"></span></span></summary>' +
      '<div class="keyword-rule-body welcome-rule-body">' +
      '<label><span>规则名称</span><input class="welcome-rule-name" maxlength="80" required></label>' +
      '<label class="checkbox welcome-rule-enabled"><input type="checkbox"><span>启用</span></label>' +
      '<label class="checkbox welcome-rule-at"><input type="checkbox"><span>欢迎时艾特成员</span></label>' +
      '<label><span>欢迎消息自动撤回（秒）</span><input class="welcome-rule-recall" type="number" min="0" max="120" required></label>' +
      '<button class="text-button danger welcome-rule-remove" type="button">删除</button>' +
      '<label class="wide"><span>消息内容</span><textarea class="welcome-rule-message" maxlength="4000" rows="3" required placeholder="例如：欢迎 {at_user} 加入 {group_name}"></textarea></label>' +
      '</div>';
    row.querySelector(".welcome-rule-name").value = rule.name || "";
    row.querySelector(".welcome-rule-message").value = rule.message || rule.content || "";
    row.querySelector(".welcome-rule-enabled input").checked = rule.enabled !== false;
    row.querySelector(".welcome-rule-at input").checked = rule.at_member === true || (!Object.prototype.hasOwnProperty.call(rule, "at_member") && String(rule.message || "").includes("{at_user}"));
    row.querySelector(".welcome-rule-recall").value = Number(rule.auto_recall_seconds || rule.recall_seconds || 0);

    var targetValues = Array.isArray(rule.group_openids)
      ? rule.group_openids
      : String(rule.group_openids || "").split(/[\s,，;；]+/).filter(Boolean);
    var targets = new Set(targetValues.includes("*") ? [] : targetValues);
    var scope = document.createElement("fieldset");
    scope.className = "global-group-scope";
    var legend = document.createElement("legend");
    legend.textContent = "覆盖群";
    var allLabel = document.createElement("label");
    allLabel.className = "checkbox";
    var allGroups = document.createElement("input");
    allGroups.type = "checkbox";
    allGroups.className = "welcome-rule-all-groups";
    allGroups.checked = targets.size === 0;
    var allText = document.createElement("span");
    allText.textContent = "全部已绑定群（包含以后新增的群）";
    allLabel.append(allGroups, allText);
    scope.append(legend, allLabel);
    var choices = document.createElement("div");
    choices.className = "group-choice-grid";
    var boundGroups = Array.isArray(welcomeConfig.groups) ? welcomeConfig.groups : [];
    var knownGroupIds = new Set();
    boundGroups.forEach(function (group) {
      knownGroupIds.add(group.group_openid);
      var label = document.createElement("label");
      label.className = "checkbox group-choice";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "welcome-rule-group";
      checkbox.value = group.group_openid;
      checkbox.checked = targets.has(group.group_openid);
      checkbox.disabled = allGroups.checked;
      var text = document.createElement("span");
      text.textContent = group.group_name || "待获取群名称";
      text.title = group.group_openid;
      label.append(checkbox, text);
      choices.appendChild(label);
    });
    appendUnboundGroupChoices(choices, targets, knownGroupIds, "welcome-rule-group");
    if (boundGroups.length || targets.size) scope.appendChild(choices);
    else {
      var noGroups = document.createElement("p");
      noGroups.className = "scope-empty";
      noGroups.textContent = "暂无已绑定群";
      scope.appendChild(noGroups);
    }
    allGroups.addEventListener("change", function () {
      choices.querySelectorAll("input").forEach(function (checkbox) {
        checkbox.disabled = allGroups.checked;
      });
    });
    row.querySelector(".welcome-rule-remove").addEventListener("click", function () {
      row.remove();
      if (!list.querySelector(".welcome-rule-row")) renderWelcomeRules([]);
    });
    row.querySelector(".welcome-rule-body").appendChild(scope);
    list.appendChild(row);
    bindKeywordRuleDisclosure(
      row,
      list,
      row.querySelector(".welcome-rule-name"),
      row.querySelector(".welcome-rule-recall"),
      row.querySelector(".welcome-rule-enabled input"),
      isNew
    );
  }

  function renderWelcomeRules(rules) {
    var list = element("welcome-rules");
    list.replaceChildren();
    if (!Array.isArray(rules) || !rules.length) {
      var empty = document.createElement("p");
      empty.className = "empty-rules";
      empty.textContent = "尚未配置入群欢迎规则";
      list.appendChild(empty);
      return;
    }
    rules.forEach(addWelcomeRule);
  }

  function readWelcomeRules() {
    return Array.from(element("welcome-rules").querySelectorAll(".welcome-rule-row")).map(function (row) {
      var allGroups = row.querySelector(".welcome-rule-all-groups").checked;
      var groupOpenids = Array.from(row.querySelectorAll(".welcome-rule-group:checked")).map(function (checkbox) { return checkbox.value; });
      if (!allGroups && !groupOpenids.length) throw new Error("请选择至少一个覆盖群，或选择全部已绑定群");
      return {
        name: row.querySelector(".welcome-rule-name").value,
        message: row.querySelector(".welcome-rule-message").value,
        enabled: row.querySelector(".welcome-rule-enabled input").checked,
        at_member: row.querySelector(".welcome-rule-at input").checked,
        auto_recall_seconds: Number(row.querySelector(".welcome-rule-recall").value),
        group_openids: allGroups ? [] : groupOpenids
      };
    });
  }

  function saveWelcomeRules() {
    var rules;
    try {
      rules = readWelcomeRules();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    var button = element("save-welcome-rules");
    button.disabled = true;
    apiPost("welcome-rules/save", { rules: rules })
      .then(function (saved) {
        welcomeConfig = saved || { groups: [], rules: [] };
        renderWelcomeRules(welcomeConfig.rules);
        toast("入群欢迎规则已保存");
      })
      .catch(function (error) { toast("保存失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function fillProviderSelect(id, emptyLabel, selectedValue) {
    var select = element(id);
    if (!select) return;
    var providers = Array.isArray(runtimeSettings.providers) ? runtimeSettings.providers : [];
    select.replaceChildren();
    var empty = document.createElement("option");
    empty.value = "";
    empty.textContent = emptyLabel;
    select.appendChild(empty);
    providers.forEach(function (provider) {
      if (!provider || !provider.id) return;
      var option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label || provider.model || provider.id;
      select.appendChild(option);
    });
    if (selectedValue && !providers.some(function (provider) { return provider.id === selectedValue; })) {
      var missing = document.createElement("option");
      missing.value = selectedValue;
      missing.textContent = "已不可用：" + selectedValue;
      select.appendChild(missing);
    }
    select.value = selectedValue || "";
  }

  function fillProviderMultiSelect(id, selectedValues) {
    var select = element(id);
    if (!select) return;
    var providers = Array.isArray(runtimeSettings.providers) ? runtimeSettings.providers : [];
    var selected = Array.isArray(selectedValues) ? selectedValues : [];
    select.replaceChildren();
    var providerById = new Map();
    providers.forEach(function (provider) {
      if (provider && provider.id) providerById.set(provider.id, provider);
    });
    var rendered = new Set();
    // Keep configured fallback order, including providers that are temporarily unavailable.
    selected.forEach(function (providerId) {
      if (!providerId || rendered.has(providerId)) return;
      rendered.add(providerId);
      var provider = providerById.get(providerId);
      var option = document.createElement("option");
      option.value = providerId;
      option.textContent = provider
        ? (provider.label || provider.model || provider.id)
        : ("已不可用：" + providerId);
      option.selected = true;
      select.appendChild(option);
    });
    providers.forEach(function (provider) {
      if (!provider || !provider.id || rendered.has(provider.id)) return;
      rendered.add(provider.id);
      var option = document.createElement("option");
      option.value = provider.id;
      option.textContent = provider.label || provider.model || provider.id;
      option.selected = false;
      select.appendChild(option);
    });
  }

  function moveSelectedOptions(id, direction) {
    var select = element(id);
    if (!select || select.disabled) return;
    if (direction < 0) {
      for (var index = 1; index < select.options.length; index += 1) {
        var option = select.options[index];
        var previous = select.options[index - 1];
        if (option.selected && !previous.selected) select.insertBefore(option, previous);
      }
      return;
    }
    for (var index = select.options.length - 2; index >= 0; index -= 1) {
      var option = select.options[index];
      var next = select.options[index + 1];
      if (option.selected && !next.selected) select.insertBefore(next, option);
    }
  }

  function selectedValues(id) {
    var select = element(id);
    if (!select) return [];
    return Array.from(select.selectedOptions).map(function (option) { return option.value; }).filter(Boolean);
  }

  function fillRuntime(settings) {
    runtimeSettings = settings || {};
    runtimePolicies = Array.isArray(runtimeSettings.global_policies)
      ? runtimeSettings.global_policies
      : [];
    if (!runtimePolicies.length) {
      var legacyKeys = [
        "global_ai_input_block_enabled", "global_ai_input_block_keywords",
        "settings_command_enabled", "settings_panel_auto_recall", "bot_message_recall_seconds", "mute_success_message",
        "global_reject_keywords", "global_message_reject_keywords", "global_message_reject_reply",
        "global_message_reject_at_member", "global_member_blacklist", "global_member_whitelist",
        "global_blacklist_reply", "global_blacklist_at_member", "global_ai_review_enabled",
        "global_ai_review_provider_id", "global_ai_review_fallback_provider_ids",
        "global_ai_review_confirm_provider_id", "global_ai_review_confirm_fallback_provider_ids", "global_ai_review_timeout_seconds",
        "global_ai_review_images_enabled", "global_ai_review_block_threshold", "global_ai_review_action",
        "global_ai_reject_reply", "global_ai_reject_at_member", "global_image_reject_keywords",
        "global_image_reject_reply", "global_image_reject_at_member", "global_image_ocr_enabled",
        "global_image_ocr_provider_id", "global_image_ocr_timeout_seconds", "global_image_ocr_max_images",
        "global_image_spam_enabled", "global_image_spam_count", "global_image_spam_window_seconds",
        "global_image_spam_group_min_members", "global_image_spam_recall_count", "global_image_spam_reply",
        "global_image_spam_at_member", "global_repeat_review_enabled", "global_repeat_count",
        "global_repeat_window_seconds", "global_repeat_mute_min_seconds", "global_repeat_mute_max_seconds",
        "global_repeat_reply", "global_repeat_at_member", "global_rate_limit_enabled",
        "global_rate_limit_count", "global_rate_limit_window_seconds", "global_rate_limit_recall_count",
        "global_rate_limit_reply", "global_rate_limit_at_member",
        "keyword_reply_cooldown_seconds", "keyword_reply_recall_seconds"
      ];
      var legacyPolicy = { name: "默认全局策略", profile_id: "default", enabled: true, group_openids: [], global_ai_input_block_enabled: false, global_ai_input_block_keywords: "" };
      legacyKeys.forEach(function (key) {
        if (Object.prototype.hasOwnProperty.call(runtimeSettings, key)) legacyPolicy[key] = runtimeSettings[key];
      });
      runtimePolicies = [legacyPolicy];
    }
    var explicitGlobalAi = runtimeSettings.global_ai;
    var globalAiSource = explicitGlobalAi && typeof explicitGlobalAi === "object"
      ? explicitGlobalAi
      : (runtimePolicies[0] || runtimeSettings);
    globalAiSettings = {};
    GLOBAL_AI_FIELDS.forEach(function (key) {
      if (Object.prototype.hasOwnProperty.call(globalAiSource, key)) {
        globalAiSettings[key] = Array.isArray(globalAiSource[key])
          ? globalAiSource[key].slice()
          : globalAiSource[key];
      }
    });
    runtimePolicyIndex = Math.min(runtimePolicyIndex, runtimePolicies.length - 1);
    fillRuntimePolicySelector();
    fillRuntimePolicy(runtimePolicies[runtimePolicyIndex]);
    element("runtime-review-interval").value = runtimeSettings.uid_review_interval_seconds || 60;
    fillRuntimePolicyFields(runtimePolicies[runtimePolicyIndex]);
    fillGlobalAiFields(globalAiSettings);
    element("runtime-live-interval").value = runtimeSettings.bilibili_live_interval_seconds || 60;
    element("runtime-dynamic-interval").value = runtimeSettings.bilibili_dynamic_interval_seconds || 180;
    element("bilibili-login-status").textContent = runtimeSettings.bilibili_logged_in ? "已登录" : "未登录";
    renderRuntimePolicyWarnings();
  }

  function renderRuntimePolicyWarnings() {
    var box = element("runtime-policy-warnings");
    if (!box) return;
    var warnings = Array.isArray(runtimeSettings.global_policy_warnings)
      ? runtimeSettings.global_policy_warnings : [];
    if (!warnings.length) {
      box.hidden = true;
      box.textContent = "";
      return;
    }
    var names = new Map((runtimeSettings.global_policy_groups || []).map(function (group) {
      return [group.group_openid, group.group_name || group.group_openid];
    }));
    box.textContent = warnings.slice(0, 5).map(function (warning) {
      var groups = (warning.group_openids || []).map(function (id) {
        return names.get(id) || id;
      });
      var suffix = groups.length ? "：" + groups.slice(0, 3).join("、") + (groups.length > 3 ? " 等" : "") : "";
      return "策略“" + warning.first_name + "”与“" + warning.second_name + "”覆盖范围重叠，按列表顺序以前者生效" + suffix + "。";
    }).join("\n");
    box.hidden = false;
  }

  function fillRuntimePolicyFields(policy) {
    policy = policy || {};
    element("runtime-ai-input-block-enabled").checked = policy.global_ai_input_block_enabled === true;
    element("runtime-ai-input-block-keywords").value = policy.global_ai_input_block_keywords || "";
    element("runtime-settings-command").checked = policy.settings_command_enabled !== false;
    element("runtime-panel-recall").checked = policy.settings_panel_auto_recall !== false;
    element("runtime-bot-message-recall").value = Number(policy.bot_message_recall_seconds || 0);
    element("runtime-verification-recall").checked = policy.verification_message_recall_enabled !== false;
    element("runtime-verification-timeout").value = Number(policy.verification_message_timeout_seconds || 120);
    element("runtime-global-reject-keywords").value = policy.global_reject_keywords || "";
    element("runtime-policy-keyword-cooldown").value = Number(policy.keyword_reply_cooldown_seconds || 0);
    element("runtime-policy-keyword-recall").value = Number(policy.keyword_reply_recall_seconds || 0);
    element("runtime-message-reject-keywords").value = policy.global_message_reject_keywords || "";
    element("runtime-message-reject-reply").value = policy.global_message_reject_reply || "";
    element("runtime-message-reject-at").checked = policy.global_message_reject_at_member === true;
    element("runtime-member-blacklist").value = policy.global_member_blacklist || "";
    element("runtime-member-whitelist").value = policy.global_member_whitelist || "";
    element("runtime-blacklist-reply").value = policy.global_blacklist_reply || "";
    element("runtime-blacklist-at").checked = policy.global_blacklist_at_member === true;
    element("runtime-mute-message").value = policy.mute_success_message || "";
    element("runtime-image-reject-keywords").value = policy.global_image_reject_keywords || "";
    element("runtime-image-reject-reply").value = policy.global_image_reject_reply || "";
    element("runtime-image-reject-at").checked = policy.global_image_reject_at_member === true;
    element("runtime-image-spam-enabled").checked = policy.global_image_spam_enabled === true;
    element("runtime-image-spam-count").value = policy.global_image_spam_count || 5;
    element("runtime-image-spam-window").value = policy.global_image_spam_window_seconds || 15;
    element("runtime-image-spam-group-min-members").value = policy.global_image_spam_group_min_members || 2;
    element("runtime-image-spam-recall-count").value = policy.global_image_spam_recall_count || 5;
    element("runtime-image-spam-reply").value = policy.global_image_spam_reply || "";
    element("runtime-image-spam-at").checked = policy.global_image_spam_at_member === true;
    element("runtime-repeat-enabled").checked = policy.global_repeat_review_enabled === true;
    element("runtime-repeat-count").value = policy.global_repeat_count || 4;
    element("runtime-repeat-window").value = policy.global_repeat_window_seconds || 30;
    element("runtime-repeat-mute-min").value = policy.global_repeat_mute_min_seconds || 60;
    element("runtime-repeat-mute-max").value = policy.global_repeat_mute_max_seconds || 600;
    element("runtime-repeat-reply").value = policy.global_repeat_reply || "";
    element("runtime-repeat-at").checked = policy.global_repeat_at_member === true;
    element("runtime-rate-enabled").checked = policy.global_rate_limit_enabled === true;
    element("runtime-rate-count").value = policy.global_rate_limit_count || 8;
    element("runtime-rate-window").value = policy.global_rate_limit_window_seconds || 10;
    element("runtime-rate-recall-count").value = policy.global_rate_limit_recall_count || 5;
    element("runtime-rate-reply").value = policy.global_rate_limit_reply || "";
    element("runtime-rate-at").checked = policy.global_rate_limit_at_member === true;
  }

  function fillGlobalAiFields(settings) {
    settings = settings || {};
    element("runtime-ai-enabled").checked = settings.global_ai_review_enabled === true;
    element("runtime-ai-timeout").value = settings.global_ai_review_timeout_seconds || 20;
    element("runtime-ai-threshold").value = settings.global_ai_review_block_threshold || 95;
    element("runtime-ai-action").value = settings.global_ai_review_action || "record_only";
    element("runtime-ai-reject-reply").value = settings.global_ai_reject_reply || "";
    element("runtime-ai-reject-at").checked = settings.global_ai_reject_at_member === true;
    element("runtime-ai-images").checked = settings.global_ai_review_images_enabled === true;
    fillProviderSelect("runtime-ai-provider", "使用当前会话模型", settings.global_ai_review_provider_id || "");
    fillProviderMultiSelect("runtime-ai-fallback-providers", settings.global_ai_review_fallback_provider_ids || []);
    fillProviderSelect("runtime-ai-confirm-provider", "不进行二次确认", settings.global_ai_review_confirm_provider_id || "");
    fillProviderMultiSelect("runtime-ai-confirm-fallback-providers", settings.global_ai_review_confirm_fallback_provider_ids || []);
    element("runtime-image-ocr-enabled").checked = settings.global_image_ocr_enabled === true;
    fillProviderSelect("runtime-image-ocr-provider", "不使用视觉 OCR 模型", settings.global_image_ocr_provider_id || "");
    element("runtime-image-ocr-timeout").value = settings.global_image_ocr_timeout_seconds || 4;
    element("runtime-image-ocr-max-images").value = settings.global_image_ocr_max_images || 1;
    var aiEnabled = element("runtime-ai-enabled").checked;
    element("runtime-ai-provider").disabled = !aiEnabled;
    element("runtime-ai-fallback-providers").disabled = !aiEnabled;
    element("runtime-ai-confirm-provider").disabled = !aiEnabled;
    element("runtime-ai-confirm-fallback-providers").disabled = !aiEnabled;
    element("runtime-ai-fallback-up").disabled = !aiEnabled;
    element("runtime-ai-fallback-down").disabled = !aiEnabled;
    element("runtime-ai-confirm-fallback-up").disabled = !aiEnabled;
    element("runtime-ai-confirm-fallback-down").disabled = !aiEnabled;
    element("runtime-image-ocr-provider").disabled = !element("runtime-image-ocr-enabled").checked;
  }

  function fillRuntimePolicySelector() {
    var select = element("runtime-policy-select");
    select.replaceChildren();
    runtimePolicies.forEach(function (policy, index) {
      var option = document.createElement("option");
      option.value = String(index);
      option.textContent = (policy.name || "未命名策略") + (policy.enabled === false ? "（停用）" : "");
      select.appendChild(option);
    });
    select.value = String(runtimePolicyIndex);
  }

  function fillRuntimePolicy(policy) {
    policy = policy || {};
    element("runtime-policy-name").value = policy.name || "";
    element("runtime-policy-enabled").checked = policy.enabled !== false;
    var selectedIds = new Set(Array.isArray(policy.group_openids) ? policy.group_openids : []);
    var all = element("runtime-policy-all-groups");
    all.checked = selectedIds.size === 0;
    var list = element("runtime-policy-groups");
    list.replaceChildren();
    var policyGroups = Array.isArray(runtimeSettings.global_policy_groups)
      ? runtimeSettings.global_policy_groups
      : [];
    var knownGroupIds = new Set();
    policyGroups.forEach(function (group) {
      knownGroupIds.add(group.group_openid);
      var label = document.createElement("label");
      label.className = "checkbox group-choice";
      var checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = group.group_openid;
      checkbox.checked = selectedIds.has(group.group_openid);
      checkbox.disabled = all.checked;
      var text = document.createElement("span");
      text.textContent = group.group_name || group.group_openid;
      text.title = group.group_openid;
      label.append(checkbox, text);
      list.appendChild(label);
    });
    appendUnboundGroupChoices(list, selectedIds, knownGroupIds);
    all.onchange = function () {
      list.querySelectorAll("input").forEach(function (input) { input.disabled = all.checked; });
    };
  }

  function readGlobalAiFields() {
    var fallbackProviders = selectedValues("runtime-ai-fallback-providers");
    var confirmFallbackProviders = selectedValues("runtime-ai-confirm-fallback-providers");
    if (fallbackProviders.length > 3 || confirmFallbackProviders.length > 3) {
      throw new Error("每组 AI 回退模型最多选择 3 个");
    }
    return {
      global_ai_review_enabled: element("runtime-ai-enabled").checked,
      global_ai_review_provider_id: element("runtime-ai-provider").value,
      global_ai_review_fallback_provider_ids: fallbackProviders,
      global_ai_review_confirm_provider_id: element("runtime-ai-confirm-provider").value,
      global_ai_review_confirm_fallback_provider_ids: confirmFallbackProviders,
      global_ai_review_timeout_seconds: Number(element("runtime-ai-timeout").value),
      global_ai_review_block_threshold: Number(element("runtime-ai-threshold").value),
      global_ai_review_action: element("runtime-ai-action").value,
      global_ai_reject_reply: element("runtime-ai-reject-reply").value,
      global_ai_reject_at_member: element("runtime-ai-reject-at").checked,
      global_ai_review_images_enabled: element("runtime-ai-images").checked,
      global_image_ocr_enabled: element("runtime-image-ocr-enabled").checked,
      global_image_ocr_provider_id: element("runtime-image-ocr-provider").value,
      global_image_ocr_timeout_seconds: Number(element("runtime-image-ocr-timeout").value),
      global_image_ocr_max_images: Number(element("runtime-image-ocr-max-images").value)
    };
  }

  function readRuntimePolicy() {
    var all = element("runtime-policy-all-groups").checked;
    var selectedGroups = Array.from(element("runtime-policy-groups").querySelectorAll("input:checked")).map(function (input) { return input.value; });
    if (!all && !selectedGroups.length) throw new Error("请选择至少一个覆盖群，或选择全部已绑定群");
    return Object.assign({}, runtimePolicies[runtimePolicyIndex], {
      name: element("runtime-policy-name").value.trim(),
      enabled: element("runtime-policy-enabled").checked,
      group_openids: all ? [] : selectedGroups,
      global_ai_input_block_enabled: element("runtime-ai-input-block-enabled").checked,
      global_ai_input_block_keywords: element("runtime-ai-input-block-keywords").value,
      settings_command_enabled: element("runtime-settings-command").checked,
      settings_panel_auto_recall: element("runtime-panel-recall").checked,
      bot_message_recall_seconds: Number(element("runtime-bot-message-recall").value),
      verification_message_recall_enabled: element("runtime-verification-recall").checked,
      verification_message_timeout_seconds: Number(element("runtime-verification-timeout").value),
      mute_success_message: element("runtime-mute-message").value,
      global_reject_keywords: element("runtime-global-reject-keywords").value,
      keyword_reply_cooldown_seconds: Number(element("runtime-policy-keyword-cooldown").value),
      keyword_reply_recall_seconds: Number(element("runtime-policy-keyword-recall").value),
      global_message_reject_keywords: element("runtime-message-reject-keywords").value,
      global_message_reject_reply: element("runtime-message-reject-reply").value,
      global_message_reject_at_member: element("runtime-message-reject-at").checked,
      global_member_blacklist: element("runtime-member-blacklist").value,
      global_member_whitelist: element("runtime-member-whitelist").value,
      global_blacklist_reply: element("runtime-blacklist-reply").value,
      global_blacklist_at_member: element("runtime-blacklist-at").checked,
      global_image_reject_keywords: element("runtime-image-reject-keywords").value,
      global_image_reject_reply: element("runtime-image-reject-reply").value,
      global_image_reject_at_member: element("runtime-image-reject-at").checked,
      global_image_spam_enabled: element("runtime-image-spam-enabled").checked,
      global_image_spam_count: Number(element("runtime-image-spam-count").value),
      global_image_spam_window_seconds: Number(element("runtime-image-spam-window").value),
      global_image_spam_group_min_members: Number(element("runtime-image-spam-group-min-members").value),
      global_image_spam_recall_count: Number(element("runtime-image-spam-recall-count").value),
      global_image_spam_reply: element("runtime-image-spam-reply").value,
      global_image_spam_at_member: element("runtime-image-spam-at").checked,
      global_repeat_review_enabled: element("runtime-repeat-enabled").checked,
      global_repeat_count: Number(element("runtime-repeat-count").value),
      global_repeat_window_seconds: Number(element("runtime-repeat-window").value),
      global_repeat_mute_min_seconds: Number(element("runtime-repeat-mute-min").value),
      global_repeat_mute_max_seconds: Number(element("runtime-repeat-mute-max").value),
      global_repeat_reply: element("runtime-repeat-reply").value,
      global_repeat_at_member: element("runtime-repeat-at").checked,
      global_rate_limit_enabled: element("runtime-rate-enabled").checked,
      global_rate_limit_count: Number(element("runtime-rate-count").value),
      global_rate_limit_window_seconds: Number(element("runtime-rate-window").value),
      global_rate_limit_recall_count: Number(element("runtime-rate-recall-count").value),
      global_rate_limit_reply: element("runtime-rate-reply").value,
      global_rate_limit_at_member: element("runtime-rate-at").checked
    });
  }

  function commitCurrentRuntimePolicy() {
    var current = readRuntimePolicy();
    if (!current.name) throw new Error("策略名称不能为空");
    runtimePolicies[runtimePolicyIndex] = current;
    return current;
  }

  function saveRuntimePolicies() {
    var globalAi;
    try {
      commitCurrentRuntimePolicy();
      globalAi = readGlobalAiFields();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    var button = element("runtime-policy-save");
    button.disabled = true;
    apiPost("global-policies/save", { profiles: runtimePolicies, global_ai: globalAi })
      .then(function (saved) {
        runtimePolicies = (saved && Array.isArray(saved.profiles)) ? saved.profiles : runtimePolicies;
        if (saved) {
          globalAiSettings = saved.global_ai || globalAi;
          runtimeSettings.global_ai = globalAiSettings;
          runtimeSettings.global_policy_warnings = Array.isArray(saved.warnings) ? saved.warnings : [];
          runtimeSettings.global_policy_groups = Array.isArray(saved.groups) ? saved.groups : runtimeSettings.global_policy_groups;
        }
        fillRuntimePolicySelector();
        fillRuntimePolicy(runtimePolicies[runtimePolicyIndex]);
        fillRuntimePolicyFields(runtimePolicies[runtimePolicyIndex]);
        fillGlobalAiFields(globalAiSettings);
        renderRuntimePolicyWarnings();
        toast("全局群策略已保存");
      })
      .catch(function (error) { toast("保存策略失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function addRuntimePolicy() {
    if (runtimePolicies.length >= 50) {
      toast("最多配置 50 套全局策略", true);
      return;
    }
    try {
      commitCurrentRuntimePolicy();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    var source = runtimePolicies[runtimePolicyIndex] || {};
    runtimePolicies.push(Object.assign({}, source, {
      profile_id: "profile-" + Date.now(),
      name: "新全局策略",
      enabled: true,
      group_openids: []
    }));
    runtimePolicyIndex = runtimePolicies.length - 1;
    fillRuntimePolicySelector();
    fillRuntimePolicy(runtimePolicies[runtimePolicyIndex]);
    fillRuntimePolicyFields(runtimePolicies[runtimePolicyIndex]);
  }

  function deleteRuntimePolicy() {
    if (runtimePolicies.length <= 1) {
      toast("至少保留一套全局策略", true);
      return;
    }
    try {
      commitCurrentRuntimePolicy();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    runtimePolicies.splice(runtimePolicyIndex, 1);
    runtimePolicyIndex = Math.min(runtimePolicyIndex, runtimePolicies.length - 1);
    fillRuntimePolicySelector();
    fillRuntimePolicy(runtimePolicies[runtimePolicyIndex]);
    fillRuntimePolicyFields(runtimePolicies[runtimePolicyIndex]);
  }

  function saveRuntime(event) {
    event.preventDefault();
    var button = element("save-runtime");
    var settings = {
      uid_review_interval_seconds: Number(element("runtime-review-interval").value),
      bilibili_live_interval_seconds: Number(element("runtime-live-interval").value),
      bilibili_dynamic_interval_seconds: Number(element("runtime-dynamic-interval").value)
    };
    var current;
    var globalAi;
    try {
      current = commitCurrentRuntimePolicy();
      globalAi = readGlobalAiFields();
    } catch (error) {
      toast(error.message, true);
      return;
    }
    runtimePolicies[runtimePolicyIndex] = current;
    button.disabled = true;
    apiPost("runtime/save", settings)
      .then(function (saved) {
        return apiPost("global-policies/save", { profiles: runtimePolicies, global_ai: globalAi }).then(function (policySaved) {
          var merged = Object.assign({}, saved || {}, {
            global_policies: policySaved && policySaved.profiles,
            global_ai: policySaved && policySaved.global_ai
          });
          fillRuntime(merged);
          toast("全局运行配置已保存");
        });
      })
      .catch(function (error) { toast("保存失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function stopBilibiliLoginPolling() {
    clearTimeout(bilibiliLoginTimer);
    bilibiliLoginTimer = undefined;
  }

  function pollBilibiliLogin() {
    if (!bilibiliLoginKey) return;
    apiPost("bilibili-login/poll", { qrcode_key: bilibiliLoginKey })
      .then(function (result) {
        var status = result && result.status ? result.status : "pending";
        if (status === "success" || status === "confirmed" || (result && result.logged_in === true)) {
          stopBilibiliLoginPolling();
          bilibiliLoginKey = "";
          element("bilibili-login-status").textContent = "已登录";
          element("bilibili-qr-status").textContent = "登录成功";
          toast("B站账号登录成功");
          return;
        }
        if (status === "expired" || status === "cancelled") {
          stopBilibiliLoginPolling();
          bilibiliLoginKey = "";
          element("bilibili-qr-status").textContent = "二维码已失效";
          return;
        }
        element("bilibili-qr-status").textContent = status === "scanned" ? "已扫码，请确认" : "等待扫码";
        bilibiliLoginTimer = setTimeout(pollBilibiliLogin, 2000);
      })
      .catch(function (error) {
        stopBilibiliLoginPolling();
        toast("查询登录状态失败：" + error.message, true);
      });
  }

  function startBilibiliLogin() {
    var button = element("start-bilibili-login");
    button.disabled = true;
    stopBilibiliLoginPolling();
    bilibiliLoginKey = "";
    element("bilibili-qr").hidden = true;
    apiPost("bilibili-login/start", {})
      .then(function (result) {
        bilibiliLoginKey = result && result.qrcode_key ? result.qrcode_key : "";
        var image = result && (result.qr_image || result.qrcode_data_url);
        if (!bilibiliLoginKey || !image) throw new Error("登录服务未返回二维码");
        element("bilibili-qr-image").src = image;
        element("bilibili-qr-status").textContent = "等待扫码";
        element("bilibili-qr").hidden = false;
        pollBilibiliLogin();
      })
      .catch(function (error) { toast("获取二维码失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function renderIdentityKind(kind) {
    if (kind === "bindings") renderBindingList(identities.bindings);
    else if (kind === "suspicious") renderSuspiciousList(identities.suspicious);
    else renderViolationList(identities.violations);
  }

  function loadIdentityKind(kind) {
    var requestId = ++identityRequests[kind];
    var listId = {
      bindings: "binding-list",
      suspicious: "suspicious-list",
      violations: "violation-list"
    }[kind];
    var list = element(listId);
    list.innerHTML = '<p class="empty">正在加载...</p>';
    var params = {
      kind: kind,
      query: (element("identity-search").value || "").trim(),
      page: identityPages[kind],
      page_size: identityPageSize
    };
    if (kind === "violations" && violationReviewStatus) {
      params.review_status = violationReviewStatus;
    }
    return apiGet("identities", params).then(function (result) {
      if (requestId !== identityRequests[kind]) return;
      result = result || {};
      var totalPages = Math.max(1, Number(result.total_pages) || 1);
      identityPages[kind] = Math.max(
        1,
        Math.min(totalPages, Number(result.page) || identityPages[kind])
      );
      identities[kind] = {
        items: Array.isArray(result.items) ? result.items : [],
        total: Math.max(0, Number(result.total) || 0),
        total_pages: totalPages
      };
      renderIdentityKind(kind);
    }).catch(function (error) {
      if (requestId !== identityRequests[kind]) return;
      identityPages[kind] = 1;
      identities[kind] = { items: [], total: 0, total_pages: 1 };
      renderIdentityKind(kind);
      list.replaceChildren();
      var message = document.createElement("p");
      message.className = "empty error";
      message.textContent = "加载失败：" + error.message;
      list.appendChild(message);
      toast("身份记录加载失败：" + error.message, true);
    });
  }

  function loadIdentities(force) {
    if (identityLoadPromise && !force) return identityLoadPromise;
    if (identitiesLoaded && !force) return Promise.resolve();
    var request = Promise.all([
      loadIdentityKind("bindings"),
      loadIdentityKind("suspicious"),
      loadIdentityKind("violations")
    ]);
    var wrapped = request.then(function (result) {
      identitiesLoaded = true;
      return result;
    }).finally(function () {
      if (identityLoadPromise === wrapped) identityLoadPromise = undefined;
    });
    identityLoadPromise = wrapped;
    return wrapped;
  }

  function exportViolations() {
    var button = element("violation-export-button");
    button.disabled = true;
    var params = { query: (element("identity-search").value || "").trim() };
    if (violationReviewStatus) params.review_status = violationReviewStatus;
    apiGet("violations/export", params).then(function (result) {
      result = result || {};
      if (typeof result.content !== "string") throw new Error("导出服务未返回 CSV 内容");
      var url = window.URL.createObjectURL(
        new Blob([result.content], { type: "text/csv;charset=utf-8" })
      );
      var link = document.createElement("a");
      link.href = url;
      link.download = result.filename || "qqgroup-admin-violations.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(function () { window.URL.revokeObjectURL(url); }, 1000);
      toast("已导出 " + (Number(result.count) || 0) + " 条违规记录");
    }).catch(function (error) {
      toast("导出失败：" + error.message, true);
    }).finally(function () {
      button.disabled = false;
    });
  }

  function load() {
    var requestId = ++loadGeneration;
    element("group-rows").innerHTML = '<tr><td class="empty" colspan="6">正在加载...</td></tr>';
    element("batch-toolbar").hidden = true;
    element("select-visible").disabled = true;
    Promise.all([apiGet("overview"), apiGet("list"), apiGet("global-keyword-replies"), apiGet("runtime"), apiGet("welcome-rules")])
      .then(function (result) {
        if (requestId !== loadGeneration) return;
        var refreshIdentities = hasLoaded;
        hasLoaded = true;
        fillOverview(result[0]);
        groups = Array.isArray(result[1]) ? result[1] : [];
        globalKeywordConfig = result[2] || { groups: [], rules: [] };
        fillRuntime(result[3]);
        welcomeConfig = result[4] || { groups: groups, rules: [] };
        groups.forEach(function (group) {
          if (group.mode === "uid") {
            group.mode = "conditional";
            if (group.uid_check_enabled == null) group.uid_check_enabled = true;
          }
          if (group.uid_exists_auto_approve == null) group.uid_exists_auto_approve = false;
          if (group.reject_keywords == null && group.uid_reject_keywords != null) {
            group.reject_keywords = group.uid_reject_keywords;
          }
        });
        selected.forEach(function (id) {
          if (!groups.some(function (group) { return group.group_openid === id; })) selected.delete(id);
        });
        render();
        if (!element("manage-view").hidden) fillManagement();
        else if (!element("manage-panel").disabled) element("manage-group").replaceChildren();
        if (!element("identities-view").hidden) loadIdentities(refreshIdentities);
        renderGlobalKeywordReplies(globalKeywordConfig.rules);
        renderWelcomeRules(welcomeConfig.rules);
      })
      .catch(function (error) {
        if (requestId !== loadGeneration) return;
        element("group-rows").innerHTML = '<tr><td class="empty error" colspan="6"></td></tr>';
        element("group-rows").querySelector("td").textContent = "加载失败：" + error.message;
        toast("加载失败：" + error.message, true);
      });
  }

  function updateConditionalFields() {
    var mode = element("mode").value;
    element("whitelist-field").hidden = mode !== "native";
    element("scan-field").hidden = mode !== "native";
    document.querySelectorAll(".condition-field").forEach(function (field) {
      field.hidden = mode !== "conditional";
    });
    updateUidDirectField();
  }

  function updateUidDirectField() {
    var direct = element("uid-exists-auto-approve");
    direct.disabled = !element("uid-check-enabled").checked;
    if (direct.disabled) direct.checked = false;
  }

  function addKeywordReply(rule) {
    var list = element("keyword-replies");
    if (list.querySelectorAll(".keyword-reply-row").length >= 100) {
      toast("每群最多配置 100 条关键词回复", true);
      return;
    }
    var empty = list.querySelector(".empty-rules");
    if (empty) empty.remove();
    var isNew = arguments.length === 0;
    var row = document.createElement("details");
    row.className = "keyword-reply-row keyword-rule-row";
    row.innerHTML =
      '<summary class="keyword-rule-summary"><strong class="keyword-rule-summary-name"></strong><span class="keyword-rule-summary-meta"><span class="keyword-rule-summary-match"></span><span class="keyword-rule-summary-state"></span></span></summary>' +
      '<div class="keyword-rule-body keyword-reply-body">' +
      '<label><span>规则名称</span><input class="keyword-reply-name" maxlength="80" required></label>' +
      '<label><span>匹配方式</span><select class="keyword-reply-mode"><option value="contains">包含关键词</option><option value="exact">完全匹配</option></select></label>' +
      '<label class="checkbox keyword-reply-enabled"><input type="checkbox"><span>启用</span></label>' +
      '<button class="text-button danger keyword-reply-remove" type="button">删除</button>' +
      '<label class="wide"><span>关键词</span><textarea class="keyword-reply-keywords" maxlength="2100" rows="3" placeholder="每行一个关键词，最多 20 个" required></textarea></label>' +
      '<label><span>关键词组合</span><select class="keyword-reply-logic"><option value="any">任一满足（OR）</option><option value="all">全部满足（AND）</option></select></label>' +
      '<label class="wide"><span>回复内容</span><textarea class="keyword-reply-content" maxlength="1000" rows="2" required></textarea></label>' +
      '</div>';
    rule = rule || {};
    var legacyKeyword = rule.keyword || "";
    row.querySelector(".keyword-reply-name").value = rule.name || rule.rule_name || legacyKeyword;
    row.querySelector(".keyword-reply-keywords").value = Array.isArray(rule.keywords)
      ? rule.keywords.join("\n")
      : (rule.keywords || legacyKeyword);
    row.querySelector(".keyword-reply-content").value = rule.reply || "";
    row.querySelector(".keyword-reply-mode").value = rule.match_type === "exact" ? "exact" : "contains";
    row.querySelector(".keyword-reply-logic").value =
      rule.condition_logic === "all" || rule.keyword_logic === "all" || rule.logic === "all"
        ? "all"
        : "any";
    row.querySelector(".keyword-reply-enabled input").checked = rule.enabled !== false;
    var groupMode = row.querySelector(".keyword-reply-mode");
    var groupLogic = row.querySelector(".keyword-reply-logic");
    constrainKeywordLogic(groupMode, groupLogic);
    groupMode.addEventListener("change", function () {
      constrainKeywordLogic(groupMode, groupLogic);
    });
    row.querySelector(".keyword-reply-remove").addEventListener("click", function () {
      row.remove();
      if (!list.querySelector(".keyword-reply-row")) renderKeywordReplies([]);
    });
    list.appendChild(row);
    bindKeywordRuleDisclosure(
      row,
      list,
      row.querySelector(".keyword-reply-name"),
      groupMode,
      row.querySelector(".keyword-reply-enabled input"),
      isNew
    );
  }

  function renderKeywordReplies(rules) {
    var list = element("keyword-replies");
    list.replaceChildren();
    if (!Array.isArray(rules) || !rules.length) {
      var empty = document.createElement("p");
      empty.className = "empty-rules";
      empty.textContent = "尚未配置单群关键词回复";
      list.appendChild(empty);
      return;
    }
    rules.forEach(addKeywordReply);
  }

  function readKeywordReplies() {
    return Array.from(element("keyword-replies").querySelectorAll(".keyword-reply-row")).map(function (row) {
      return {
        name: row.querySelector(".keyword-reply-name").value,
        keywords: row.querySelector(".keyword-reply-keywords").value,
        condition_logic: row.querySelector(".keyword-reply-logic").value,
        reply: row.querySelector(".keyword-reply-content").value,
        match_type: row.querySelector(".keyword-reply-mode").value,
        enabled: row.querySelector(".keyword-reply-enabled input").checked
      };
    });
  }

  function openEditor(group) {
    editingGroup = group;
    element("dialog-title").textContent = group.group_name || "编辑群审核";
    element("dialog-subtitle").textContent = group.group_openid;
    element("mode").value = group.mode === "uid" ? "conditional" : (group.mode || "off");
    if (!element("mode").value) element("mode").value = "off";
    element("whitelist").value = group.whitelist_qq_numbers || "";
    element("uid-check-enabled").checked = group.uid_check_enabled === true;
    element("uid-exists-auto-approve").checked =
      group.uid_check_enabled === true && group.uid_exists_auto_approve === true;
    element("approve-keywords").value = group.approve_keywords || "";
    element("reject-keywords").value = group.reject_keywords || group.uid_reject_keywords || "";
    element("condition-logic").value = group.condition_logic || "all";
    if (!element("condition-logic").value) element("condition-logic").value = "all";
    element("fallback-action").value = group.fallback_action || "pending";
    if (!element("fallback-action").value) element("fallback-action").value = "pending";
    element("reject-reason").value = group.button_reject_reason || "管理员拒绝";
    element("scan-pending").checked = group.scan_pending !== false;
    element("fallback-human-verify-enabled").checked = group.fallback_human_verify_enabled === true;
    element("moderation-enabled").checked = group.moderation_enabled === true;
    element("moderation-exempt-admins").checked = group.moderation_exempt_admins !== false;
    element("member-blacklist").value = group.member_blacklist || "";
    element("member-whitelist").value = group.member_whitelist || "";
    element("blacklist-reply").value = group.blacklist_reply || "";
    element("blacklist-at").checked = group.blacklist_at_member === true;
    element("message-reject-keywords").value = group.message_reject_keywords || "";
    element("message-reject-reply").value = group.message_reject_reply || "";
    element("message-reject-at").checked = group.message_reject_at_member === true;
    element("image-keyword-review-enabled").checked = group.image_keyword_review_enabled === true;
    element("image-reject-keywords").value = group.image_reject_keywords || "";
    element("image-reject-reply").value = group.image_reject_reply || "";
    element("image-reject-at").checked = group.image_reject_at_member === true;
    renderKeywordReplies(group.keyword_replies);
    element("bilibili-uids").value = group.bilibili_uids || "";
    element("bilibili-dynamic-enabled").checked = group.bilibili_dynamic_enabled === true;
    element("bilibili-live-enabled").checked = group.bilibili_live_enabled === true;
    updateConditionalFields();
    element("edit-dialog").showModal();
  }

  function save(event) {
    event.preventDefault();
    var button = element("save-button");
    var body = {
      group_openid: editingGroup.group_openid,
      mode: element("mode").value,
      whitelist_qq_numbers: element("whitelist").value,
      uid_check_enabled: element("uid-check-enabled").checked,
      uid_exists_auto_approve: element("uid-exists-auto-approve").checked,
      approve_keywords: element("approve-keywords").value,
      reject_keywords: element("reject-keywords").value,
      condition_logic: element("condition-logic").value,
      fallback_action: element("fallback-action").value,
      button_reject_reason: element("reject-reason").value,
      scan_pending: element("scan-pending").checked,
      fallback_human_verify_enabled: element("fallback-human-verify-enabled").checked,
      moderation_enabled: element("moderation-enabled").checked,
      moderation_exempt_admins: element("moderation-exempt-admins").checked,
      member_blacklist: element("member-blacklist").value,
      member_whitelist: element("member-whitelist").value,
      blacklist_reply: element("blacklist-reply").value,
      blacklist_at_member: element("blacklist-at").checked,
      message_reject_keywords: element("message-reject-keywords").value,
      message_reject_reply: element("message-reject-reply").value,
      message_reject_at_member: element("message-reject-at").checked,
      image_keyword_review_enabled: element("image-keyword-review-enabled").checked,
      image_reject_keywords: element("image-reject-keywords").value,
      image_reject_reply: element("image-reject-reply").value,
      image_reject_at_member: element("image-reject-at").checked,
      keyword_replies: readKeywordReplies(),
      bilibili_uids: element("bilibili-uids").value,
      bilibili_dynamic_enabled: element("bilibili-dynamic-enabled").checked,
      bilibili_live_enabled: element("bilibili-live-enabled").checked
    };
    button.disabled = true;
    apiPost("save", body)
      .then(function () {
        element("edit-dialog").close();
        toast("配置已保存");
        load();
      })
      .catch(function (error) { toast("保存失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function openBatchEditor() {
    if (!selected.size) return;
    var form = element("batch-edit-form");
    form.reset();
    form.querySelectorAll("[data-controls]").forEach(function (toggle) {
      element(toggle.dataset.controls).disabled = true;
    });
    element("batch-edit-dialog").showModal();
  }

  function batchChanges() {
    var changes = {};
    [
      ["batch-mode", "mode", false],
      ["batch-uid-check-enabled", "uid_check_enabled", true],
      ["batch-uid-exists-auto-approve", "uid_exists_auto_approve", true],
      ["batch-condition-logic", "condition_logic", false],
      ["batch-fallback-action", "fallback_action", false],
      ["batch-scan-pending", "scan_pending", true],
      ["batch-fallback-human-verify", "fallback_human_verify_enabled", true],
      ["batch-moderation-enabled", "moderation_enabled", true],
      ["batch-moderation-exempt-admins", "moderation_exempt_admins", true],
      ["batch-blacklist-at", "blacklist_at_member", true],
      ["batch-message-at", "message_reject_at_member", true],
      ["batch-image-keyword-enabled", "image_keyword_review_enabled", true],
      ["batch-image-at", "image_reject_at_member", true],
      ["batch-bilibili-dynamic-enabled", "bilibili_dynamic_enabled", true],
      ["batch-bilibili-live-enabled", "bilibili_live_enabled", true]
    ].forEach(function (item) {
      var value = element(item[0]).value;
      if (value !== "") changes[item[1]] = item[2] ? value === "true" : value;
    });
    document.querySelectorAll("[data-controls]").forEach(function (toggle) {
      if (!toggle.checked) return;
      var value = element(toggle.dataset.controls).value;
      changes[toggle.dataset.field] = element(toggle.dataset.controls).type === "number"
        ? Number(value)
        : value;
    });
    return changes;
  }

  function saveBatch(event) {
    event.preventDefault();
    var ids = selectedGroupIds();
    var changes = batchChanges();
    if (!ids.length) {
      element("batch-edit-dialog").close();
      return;
    }
    if (!Object.keys(changes).length) {
      toast("请至少选择一个要覆盖的字段", true);
      return;
    }
    var button = element("batch-save-button");
    button.disabled = true;
    apiPost("batch-save", { group_openids: ids, changes: changes })
      .then(function () {
        element("batch-edit-dialog").close();
        toast("已保存 " + ids.length + " 个群的配置");
        load();
      })
      .catch(function (error) { toast("批量保存失败：" + error.message, true); })
      .finally(function () { button.disabled = false; });
  }

  function confirmAction(title, text, callback) {
    var dialog = element("confirm-dialog");
    element("confirm-title").textContent = title;
    element("confirm-text").textContent = text;
    dialog.returnValue = "";
    dialog.onclose = function () {
      if (dialog.returnValue === "confirm") callback();
    };
    dialog.showModal();
  }

  var managePanel = element("manage-panel");
  var manageGroup = element("manage-group");
  var manageSource = element("manage-source");
  var manageAction = element("manage-action");
  var manageTargets = element("manage-targets");
  var manageResults = element("manage-results");
  var manageCursors = [""];
  var managePage = 0;
  var manageLabels = {
    member: "查询成员详情", kick: "踢出群聊", mute: "禁言", unmute: "解除禁言",
    blacklist_add: "加入本群黑名单", blacklist_del: "移出本群黑名单",
    global_add: "全局拉黑", global_del: "解除全局拉黑",
    recall: "撤回发言", at_all: "发送全体提醒", settings: "保存联动设置",
    send_file: "发送群文件", sync_panel: "同步指令面板",
    approve: "同意入群", decline: "拒绝入群"
  };

  var commandDialog = element("command-dialog");
  var commandList = element("command-fields");
  var commandSearch = element("command-search");
  var commandDirty = false;
  var commandBusy = false;

  function commandAlert(message, danger) {
    var node = element("command-alert");
    node.hidden = !message;
    node.classList.toggle("error", Boolean(danger));
    node.textContent = message || "";
  }

  function commandControls(busy) {
    commandBusy = busy;
    element("manage-commands").disabled = busy;
    commandList.disabled = busy;
    commandSearch.disabled = busy || !commandList.childElementCount;
    element("command-reset-all").disabled = commandSearch.disabled;
    element("command-save").disabled = commandSearch.disabled;
    element("command-retry").hidden = busy || !!commandList.childElementCount;
  }

  function filterCommands() {
    var query = commandSearch.value.trim().toLowerCase();
    var visible = 0;
    commandList.querySelectorAll(".command-row").forEach(function (row) {
      var names = row.dataset.defaultName + " " + row.querySelector(".command-name").value;
      row.hidden = !names.toLowerCase().includes(query);
      if (!row.hidden) visible++;
    });
    element("command-empty").hidden = visible > 0 || !commandList.childElementCount;
    element("command-list").scrollTop = 0;
  }

  function renderCommand(data) {
    var row = element("command-template").content.firstElementChild.cloneNode(true);
    row.dataset.key = data.key;
    row.dataset.defaultName = data.default_name;
    row.querySelector("strong").textContent = data.default_name;
    var name = row.querySelector(".command-name");
    var original = row.querySelector(".command-recall-toggle");
    var reply = row.querySelector(".command-reply-recall");
    var seconds = row.querySelector(".command-recall-seconds");
    name.setAttribute("aria-label", data.default_name + " 的自定义名称");
    original.setAttribute("aria-label", data.default_name + " 尝试撤回原消息");
    reply.setAttribute("aria-label", data.default_name + " 的回复撤回设置");
    seconds.setAttribute("aria-label", data.default_name + " 的撤回延时秒数");
    function updateDelay() {
      seconds.disabled = !original.checked && reply.value !== "on";
      if (seconds.disabled && (!Number.isInteger(seconds.valueAsNumber) ||
          seconds.valueAsNumber < 1 || seconds.valueAsNumber > 110)) {
        seconds.value = data.recall_seconds;
      }
    }
    name.value = data.name;
    original.checked = data.recall_enabled;
    reply.value = data.reply_recall;
    seconds.value = data.recall_seconds;
    updateDelay();
    original.addEventListener("change", updateDelay);
    reply.addEventListener("change", updateDelay);
    var reset = row.querySelector("button");
    reset.setAttribute("aria-label", data.default_name + " 恢复默认");
    reset.addEventListener("click", function () { resetCommand(row); });
    return row;
  }

  function resetCommand(row) {
    row.querySelector(".command-name").value = row.dataset.defaultName;
    row.querySelector(".command-recall-toggle").checked = false;
    row.querySelector(".command-reply-recall").value = "inherit";
    var seconds = row.querySelector(".command-recall-seconds");
    seconds.value = 10;
    seconds.disabled = true;
    commandDirty = true;
    commandAlert("已恢复默认值，保存后生效。");
  }

  function readCommands() {
    var rows = Array.from(commandList.querySelectorAll(".command-row"));
    var names = new Map([["踢人", "kick"]]);
    rows.forEach(function (row) { names.set(row.dataset.defaultName.toLowerCase(), row.dataset.key); });
    return rows.map(function (row) {
      var key = row.dataset.key;
      var input = row.querySelector(".command-name");
      var name = input.value.trim();
      var seconds = row.querySelector(".command-recall-seconds");
      function invalid(field, message) {
        if (row.hidden) {
          commandSearch.value = "";
          filterCommands();
        }
        field.focus();
        throw new Error("“" + row.dataset.defaultName + "”" + message);
      }
      if (!/^[\u4e00-\u9fffA-Za-z0-9_-]{1,20}$/.test(name) || !/[\u4e00-\u9fffA-Za-z]/.test(name)) {
        invalid(input, "请输入 1 至 20 个汉字、英文字母、数字、下划线或短横线，至少包含一个汉字或字母。");
      }
      var previous = names.get(name.toLowerCase());
      if (previous && previous !== key) invalid(input, "与其他指令重名，请更换名称。");
      names.set(name.toLowerCase(), key);
      if (!seconds.checkValidity()) invalid(seconds, "的撤回延时应为 1 至 110 秒的整数。");
      return {
        key: key, name: name,
        recall_enabled: row.querySelector(".command-recall-toggle").checked,
        reply_recall: row.querySelector(".command-reply-recall").value,
        recall_seconds: seconds.valueAsNumber
      };
    });
  }

  async function openCommandSettings() {
    if (commandBusy) return;
    if (!commandDialog.open) commandDialog.showModal();
    commandSearch.value = "";
    if (commandDirty) {
      filterCommands();
      return commandAlert("已保留本页尚未保存的修改。");
    }
    commandList.replaceChildren();
    element("command-empty").hidden = true;
    commandControls(true);
    commandAlert("正在加载指令设置…");
    try {
      var result = await apiGet("commands");
      if (!result || !Array.isArray(result.commands) || !result.commands.length) {
        throw new Error("未收到指令列表");
      }
      commandList.replaceChildren(...result.commands.map(renderCommand));
      element("command-list").scrollTop = 0;
      commandAlert("");
    } catch (error) {
      commandAlert("加载失败，请重新加载。" + (error.message || ""), true);
    } finally {
      commandControls(false);
    }
  }

  async function saveCommandSettings(event) {
    event.preventDefault();
    if (commandBusy || !commandList.childElementCount) return;
    try {
      var rows = readCommands();
      commandControls(true);
      commandAlert("正在保存…");
      await apiPost("commands/save", { commands: rows });
      commandDirty = false;
      commandDialog.close();
      toast("指令设置已保存");
    } catch (error) {
      commandAlert(error.message || "保存失败", true);
    } finally {
      commandControls(false);
    }
  }

  function manageAlert(message, danger) {
    var alert = element("manage-alert");
    alert.hidden = !message;
    alert.classList.toggle("config-warning", Boolean(danger));
    alert.textContent = message;
  }

  function fillManagement(groupId, target) {
    if (managePanel.disabled) return;
    var previous = groupId || manageGroup.value;
    manageGroup.replaceChildren();
    var bound = groups.filter(function (group) { return group.bound; });
    var names = new Set();
    var duplicateNames = new Set();
    bound.forEach(function (group) {
      if (names.has(group.group_name)) duplicateNames.add(group.group_name);
      names.add(group.group_name);
    });
    bound.forEach(function (group) {
      var name = group.group_name || group.group_openid;
      if (duplicateNames.has(name)) name += " · " + group.group_openid;
      manageGroup.add(new Option(name, group.group_openid));
    });
    if (previous) manageGroup.value = previous;
    if (!manageGroup.value && !groupId) manageGroup.selectedIndex = 0;
    if (groupId) manageSource.value = "recent";
    loadManagement(0, target);
  }

  function openManagement(groupId, target) {
    if (managePanel.disabled) return toast("正在处理群管操作，请稍候");
    if (!groups.some(function (g) { return g.bound && g.group_openid === groupId; })) {
      return toast("此群已解绑，请重新绑定后再操作", true);
    }
    fillManagement(groupId, target);
    setView("manage");
    element("manage-tab").focus();
  }

  function manageIds() {
    return Array.from(new Set(manageTargets.value.split(/[\s,，;；]+/).filter(Boolean)));
  }

  function syncTargets() {
    var ids = manageIds();
    manageResults.querySelectorAll("input[type=checkbox]").forEach(function (box) {
      box.disabled = manageSource.value === "global_list" && manageAction.value === "global_add";
      box.checked = ids.includes(box.value);
    });
    element("manage-selected").textContent = "已选 " + ids.length + " / 20 人";
    element("manage-clear").disabled = !ids.length;
  }

  function manageFields() {
    var action = manageAction.value;
    element("manage-mute-field").hidden = element("manage-seconds").disabled = action !== "mute";
    element("manage-count-field").hidden = element("manage-count").disabled = action !== "recall";
    element("manage-submit").textContent = action === "member" ? "查询" : "下一步";
    element("manage-hint").textContent = {
      member: "选择一人查询详情。QQ 未开放查询权限时，可从最近发言成员中选择目标，再切换操作。",
      recall: "选择一人仅撤回其发言。清空目标可撤回本群最近发言，限机器人收到且仍可撤回的消息。",
      kick: "仅从当前群移除，是否同时撤回发言取决于全局联动设置。",
      mute: "禁言时长为 1 秒至 30 天。每次最多操作 20 人。",
      blacklist_add: "插件在本群拦截该成员发言。其他群不受影响。",
      global_add: "请使用当前群成员 OpenID。名单保存后会立即尝试移除当前群目标，后续群内命中是否自动踢出由开关控制，消息撤回按独立开关尝试执行。",
      global_del: "移除插件全局记录。保留本群及群策略中另行配置的黑名单。",
      blacklist_del: "仅移除本群拦截记录，插件全局黑名单仍然生效。"
    }[action] || "勾选成员或填写 OpenID，每次最多 20 人。";
  }

  function memberRole(member) {
    return member.bot ? "机器人" : ({ owner: "群主", admin: "管理员", member: "成员" }[member.member_role] || "");
  }

  function manageDetails(action, data) {
    var body = document.createElement("div");
    body.className = "identity-card-body";
    if (action === "info") {
      recordField(body, "群名称", data.group_name);
      recordField(body, "成员数", data.group_member_num);
      recordField(body, "群分类", data.group_class_text);
      recordField(body, "群标签", (data.group_tags || []).join("、"));
      recordField(body, "群简介", data.group_finger_memo);
      recordField(body, "群 OpenID", data.group_openid, true);
      recordField(body, "跨应用群 OpenID", data.union_group_openid, true);
      recordField(body, "群主 OpenID", data.owner_openid, true);
      recordField(body, "群主联合 OpenID", data.owner_union_openid, true);
    } else if (action === "state") {
      recordField(body, "机器人角色", memberRole(data));
      recordField(body, "机器人 OpenID", data.member_openid, true);
      recordField(body, "允许主动推送", data.allow_proactive_msg == null ? "未知" : data.allow_proactive_msg ? "是" : "否");
      recordField(body, "接收消息范围", {
        all: "全部消息", only_mention: "仅 @ 机器人", mention_and_context: "@ 机器人及上下文"
      }[data.recv_msg_setting] || data.recv_msg_setting);
      var permissions = { remove_member: "移除成员", recall_others_message: "撤回他人消息", at_all_members: "@全体成员" };
      Object.keys(permissions).forEach(function (key) {
        var setting = (data.admin_permissions || []).find(function (item) { return item.permission === key; });
        recordField(body, permissions[key], !setting ? "未返回" : setting.group_authorized ? "群主已授权" : "群主未授权");
      });
      recordField(body, "入群时间", timestamp(data.joined_at));
    } else {
      recordField(body, "成员昵称", data.username);
      recordField(body, "身份", memberRole(data));
      recordField(body, "成员 OpenID", data.member_openid, true);
      recordField(body, "联合 OpenID", data.union_openid, true);
      recordField(body, "入群时间", timestamp(data.joined_at));
    }
    return body;
  }

  function renderManagement(source, data) {
    if (source === "member") {
      element("member-fields").replaceChildren(manageDetails(source, data));
      element("member-dialog").showModal();
      return;
    }
    if (source === "info" || source === "state") {
      manageResults.appendChild(manageDetails(source, data));
      return;
    }
    if (source === "global_list") {
      element("manage-kick").checked = data.kick_enabled === true;
      element("manage-recall").checked = data.recall_enabled !== false;
      element("manage-limit").value = data.recall_count || 5;
      element("manage-settings").hidden = false;
    }
    if (source === "mute_state") {
      var rule = data.global_rule || {};
      var body = document.createElement("div");
      body.className = "identity-card-body";
      recordField(body, "全员禁言", { none: "未开启", always: "始终禁言", schedule: "定时禁言" }[rule.mode] || rule.mode);
      (rule.schedule_rules || []).concat(rule.recurring_rules || []).forEach(function (item) {
        recordField(body, item.enabled ? "启用" : "停用", item.weekdays
          ? "周" + item.weekdays.join("、") + " " + item.start_time + " 至 " + item.end_time
          : item.start_at + " 至 " + item.end_at);
      });
      manageResults.appendChild(body);
    }
    var rows = data.members || data.users || data.announces || data.requests || [];
    if (!rows.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "暂无记录";
      manageResults.appendChild(empty);
    }
    var selectable = !element("manage-actions").hidden;
    element("manage-filter").hidden = !selectable || !rows.length;
    rows.forEach(function (member) {
      var row = document.createElement("div");
      row.className = "manage-row";
      var id = member.member_openid;
      var label = document.createElement(selectable ? "label" : "div");
      if (selectable && id) {
        var box = document.createElement("input");
        box.type = "checkbox";
        box.className = "selection-checkbox";
        box.value = id;
        box.addEventListener("change", function () {
          var ids = manageIds().filter(function (value) { return value !== id; });
          if (box.checked && ids.length >= 20) toast("单次最多选择 20 人", true);
          else if (box.checked) ids.push(id);
          manageTargets.value = ids.join(", ");
          syncTargets();
        });
        label.appendChild(box);
      }
      var main = document.createElement("div");
      var title = document.createElement("strong");
      var detail = document.createElement("small");
      if (source === "announcements") {
        title.textContent = (member.type === "instruction" ? "入群须知" : member.pinned ? "置顶公告" : "公告") +
          " · " + identityText(member.publisher_name) + " · " + timestamp(member.publish_time);
        detail.textContent = identityText(member.content);
        (member.images || []).forEach(function (image, index) {
          if (typeof image !== "string" || !/^https:\/\//i.test(image)) return;
          var link = document.createElement("a");
          link.href = image;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = "查看图片 " + (index + 1);
          detail.append(" ", link);
        });
      } else {
        title.textContent = [member.username || (source === "blacklist" ? "本群记录" : "未提供昵称"), memberRole(member), member.source_group,
          member.banned_at && "拉黑于 " + timestamp(member.banned_at),
          member.mute_expire_at && "禁言至 " + timestamp(member.mute_expire_at)].filter(Boolean).join(" · ");
        detail.textContent = [id, member.union_openid && "联合 ID " + member.union_openid, member.answer].filter(Boolean).join(" · ");
      }
      main.append(title, detail);
      label.appendChild(main);
      row.appendChild(label);
      var actions = document.createElement("div");
      actions.className = "batch-actions";
      var quick = {
        recent: ["member", "global_add", "kick"], members: ["member", "global_add", "kick"],
        global_list: ["global_del"], blacklist: ["blacklist_del"], mute_state: ["unmute"], joins: ["approve", "decline"]
      }[source] || [];
      if (id) quick.forEach(function (action) {
        if (["global_add", "kick"].includes(action) && (member.bot || ["owner", "admin"].includes(member.member_role))) return;
        actions.appendChild(actionButton(action === "member" ? "详情" : manageLabels[action],
          ["kick", "decline", "global_add"].includes(action) ? "danger" : "primary", function () {
            manageSubmit(action, { member_openids: [id], join_request_id: member.join_request_id }, member.username);
          }));
      });
      if (actions.childElementCount) row.appendChild(actions);
      manageResults.appendChild(row);
    });
    syncTargets();
    manageCursors.length = managePage + 1;
    if (data.next_cursor) manageCursors.push(data.next_cursor);
    element("manage-pager").hidden = manageCursors.length < 2;
    element("manage-prev").disabled = !managePage;
    element("manage-next").disabled = !data.next_cursor;
    element("manage-page").textContent = "第 " + (managePage + 1) + " 页";
  }

  async function manageRequest(payload, onSuccess, previousResult) {
    if (managePanel.disabled || !manageGroup.value) return;
    managePanel.disabled = true;
    element("refresh-button").disabled = true;
    manageAlert("正在处理…");
    var response;
    try {
      response = await apiPost("manage", Object.assign({ group_openid: manageGroup.value }, payload));
    } catch (error) {
      var prefix = previousResult ? previousResult + "\n刷新列表失败，" : "";
      return manageAlert(prefix + (error.message || "请求失败"), true);
    } finally {
      managePanel.disabled = false;
      element("refresh-button").disabled = false;
    }
    manageAlert("");
    onSuccess(response);
  }

  function loadManagement(page, target, message) {
    if (managePanel.disabled) return;
    var source = manageSource.value;
    managePage = page;
    manageTargets.value = target || "";
    element("manage-search").value = "";
    manageResults.replaceChildren();
    ["manage-settings", "manage-actions", "manage-at-all", "manage-send-file", "manage-sync-panel", "manage-filter", "manage-pager"].forEach(function (id) {
      element(id).hidden = true;
    });
    if (!manageGroup.value) return manageAlert("请先在目标群发送 /审核设置 并绑定群。");
    if (["at_all", "send_file", "sync_panel"].includes(source)) {
      var form = element("manage-" + source.replace("_", "-"));
      form.reset();
      form.hidden = false;
      return manageAlert(message);
    }
    var options = {
      global_list: ["global_del", "global_add"],
      blacklist: ["blacklist_del", "blacklist_add"],
      recent: ["member", "mute", "unmute", "recall", "blacklist_add", "global_add", "kick"],
      members: ["member", "mute", "unmute", "recall", "blacklist_add", "global_add", "kick"],
      mute_state: ["unmute", "mute", "member"]
    }[source];
    if (options) {
      element("manage-actions").hidden = false;
      manageAction.replaceChildren();
      options.forEach(function (action) { manageAction.add(new Option(manageLabels[action], action)); });
      manageFields();
      syncTargets();
    }
    manageRequest({ action: source, cursor: manageCursors[page] }, function (data) {
      renderManagement(source, data);
      manageAlert(message);
    }, message);
  }

  function manageSubmit(action, fields, username) {
    var ids = fields.member_openids || [];
    if (ids.length > 20) return toast("单次最多操作 20 人", true);
    if (action === "member") {
      if (ids.length !== 1) return toast("请选择一名成员", true);
      return manageRequest({ action: action, member_openids: ids }, function (data) { renderManagement(action, data); });
    }
    if (!ids.length && !["recall", "settings", "at_all", "send_file", "sync_panel"].includes(action)) return toast("请先选择目标成员", true);
    if (action === "recall" && ids.length > 1) return toast("撤回仅支持单人或本群", true);
    var groupId = manageGroup.value;
    var scope = "“" + manageGroup.selectedOptions[0].text + "”";
    var description = {
      settings: "应用到所有已绑定群。全局拉黑保存后立即尝试从当前群踢出目标。后续发言命中自动踢出" + (fields.kick_enabled ? "开启" : "关闭") +
        "，成员发言撤回" + (fields.recall_enabled ? "开启，每人最多 " + fields.recall_count + " 条" : "关闭") + "。",
      global_add: "适用于全部已绑定群。保存名单后会立即尝试从" + scope + "移除，其他群在检测到该成员发言时是否移除由自动踢出开关控制，发言撤回按独立设置尝试。",
      global_del: "从所有已绑定群共用的全局黑名单中移除。不会更改本群名单或其他策略。",
      kick: "从" + scope + "移除成员，按设置撤回发言。该操作无法撤销。",
      mute: "在" + scope + "禁言 " + fields.seconds + " 秒。",
      send_file: "将文件发送至" + scope + "。\n" + (fields.file_name || "") + "\n" + fields.url,
      sync_panel: "更新" + scope + "所用机器人的指令面板，适用于该机器人的全部群。",
      recall: "撤回" + scope + (ids.length ? "指定成员" : "全群成员") + "最近 " + fields.count + " 条消息。该操作无法撤销。",
      at_all: "将使用" + scope + "今天的全体提醒额度。发送内容如下\n" + fields.content
    }[action] || "仅对" + scope + "执行此操作。";
    if (ids.length) description += "\n目标 " + ids.length + " 人\n" + (username ? username + " · " : "") + ids.join("\n");
    confirmAction("确认" + manageLabels[action], description, function () {
      if (groupId !== manageGroup.value) return toast("目标群已更改，请重新选择", true);
      manageRequest(Object.assign({ action: action, confirmed: true }, fields), function (result) {
        var message = result.message || "操作已完成";
        if (typeof result.member_blacklist === "string") {
          var group = groups.find(function (g) { return g.group_openid === groupId; });
          if (group) group.member_blacklist = result.member_blacklist;
        }
        loadManagement(0, "", message);
      });
    });
  }

  manageGroup.addEventListener("change", function () { loadManagement(0); });
  manageSource.addEventListener("change", function () { loadManagement(0); });
  element("manage-global").addEventListener("click", function () {
    manageSource.value = "global_list";
    loadManagement(0);
  });
  element("manage-commands").addEventListener("click", openCommandSettings);
  element("command-retry").addEventListener("click", openCommandSettings);
  element("command-form").addEventListener("submit", saveCommandSettings);
  commandSearch.addEventListener("input", filterCommands);
  commandSearch.addEventListener("keydown", function (event) {
    if (event.key === "Enter") event.preventDefault();
  });
  commandList.addEventListener("input", function () {
    commandDirty = true;
    commandAlert("");
  });
  function closeCommands() {
    if (commandBusy && commandList.childElementCount) return;
    commandDialog.close();
    if (commandDirty) toast("已暂存本页修改，保存后才会生效。");
  }
  element("command-close").addEventListener("click", closeCommands);
  element("command-cancel").addEventListener("click", closeCommands);
  commandDialog.addEventListener("cancel", function (event) {
    event.preventDefault();
    closeCommands();
  });
  element("command-reset-all").addEventListener("click", function () {
    confirmAction("全部恢复默认", "将重置全部指令名称及撤回选项，包括筛选范围外的指令。保存后生效。", function () {
      commandSearch.value = "";
      commandList.querySelectorAll(".command-row").forEach(resetCommand);
      filterCommands();
    });
  });
  element("manage-reload").addEventListener("click", function () { loadManagement(0); });
  element("manage-prev").addEventListener("click", function () { loadManagement(managePage - 1); });
  element("manage-next").addEventListener("click", function () { loadManagement(managePage + 1); });
  manageAction.addEventListener("change", function () {
    if (manageSource.value === "global_list") {
      // Global entries may contain the source group's member ID.
      if (manageResults.querySelector("input:checked")) manageTargets.value = "";
      syncTargets();
    }
    manageFields();
  });
  manageTargets.addEventListener("input", syncTargets);
  element("manage-clear").addEventListener("click", function () { manageTargets.value = ""; syncTargets(); });
  element("manage-search").addEventListener("input", function (event) {
    var query = event.target.value.trim().toLowerCase();
    manageResults.querySelectorAll(".manage-row").forEach(function (row) {
      row.hidden = !row.firstChild.textContent.toLowerCase().includes(query);
    });
  });
  element("manage-actions").addEventListener("submit", function (event) {
    event.preventDefault();
    var fields = { member_openids: manageIds() };
    if (manageAction.value === "mute") fields.seconds = Number(element("manage-seconds").value);
    if (manageAction.value === "recall") fields.count = Number(element("manage-count").value);
    manageSubmit(manageAction.value, fields);
  });
  element("manage-send-file").addEventListener("submit", function (event) {
    event.preventDefault();
    manageSubmit("send_file", {
      url: element("manage-url").value.trim(),
      file_name: element("manage-file-name").value.trim()
    });
  });
  element("manage-sync-panel").addEventListener("submit", function (event) {
    event.preventDefault();
    manageSubmit("sync_panel", {});
  });
  element("manage-at-all").addEventListener("submit", function (event) {
    event.preventDefault();
    var content = element("manage-content").value.trim();
    if (!content) return toast("请填写提醒内容", true);
    manageSubmit("at_all", { content: content });
  });
  element("manage-settings").addEventListener("submit", function (event) {
    event.preventDefault();
    manageSubmit("settings", {
      kick_enabled: element("manage-kick").checked,
      recall_enabled: element("manage-recall").checked,
      recall_count: Number(element("manage-limit").value)
    });
  });

  function syncGroup(group) {
    confirmAction("应用群审核配置", "将当前配置应用到“" + group.group_name + "”？", function () {
      apiPost("sync", { group_openid: group.group_openid })
        .then(function () { toast("配置已应用"); load(); })
        .catch(function (error) { toast("应用失败：" + error.message, true); });
    });
  }

  function syncSelectedGroups() {
    var ids = selectedGroupIds();
    if (!ids.length) return;
    confirmAction("批量应用群审核配置", "将当前配置应用到已选择的 " + ids.length + " 个群？", function () {
      var button = element("batch-sync-button");
      button.disabled = true;
      apiPost("batch-sync", { group_openids: ids })
        .then(function (data) {
          var results = Array.isArray(data) ? data : (data && Array.isArray(data.results) ? data.results : []);
          var failed = results.filter(function (result) { return result.ok === false; }).length;
          if (!failed && data && Number.isInteger(data.failed)) failed = data.failed;
          var firstFailure = results.find(function (result) { return result.ok === false; });
          var failedGroup = firstFailure && groups.find(function (group) {
            return group.group_openid === firstFailure.group_openid;
          });
          var failureDetail = firstFailure
            ? "；首项：“" + (failedGroup ? failedGroup.group_name : firstFailure.group_openid) + "” " + firstFailure.error
            : "";
          toast(
            failed
              ? "批量应用完成：成功 " + (ids.length - failed) + " 个，失败 " + failed + " 个" + failureDetail
              : "已应用 " + ids.length + " 个群的配置",
            failed > 0
          );
          load();
        })
        .catch(function (error) { toast("批量应用失败：" + error.message, true); })
        .finally(function () { button.disabled = false; });
    });
  }

  function removeGroup(group) {
    confirmAction("移除群配置", "确认移除“" + group.group_name + "”？启用中的策略需先关闭并应用。", function () {
      apiPost("delete", { group_openid: group.group_openid })
        .then(function () { toast("群配置已移除"); load(); })
        .catch(function (error) { toast("移除失败：" + error.message, true); });
    });
  }

  element("refresh-button").addEventListener("click", load);
  element("violation-export-button").addEventListener("click", exportViolations);
  var viewNames = ["groups", "manage", "global-keywords", "runtime", "identities"];
  viewNames.forEach(function (name) {
    element(name + "-tab").addEventListener("click", function () { setView(name); });
  });
  document.querySelector(".view-tabs").addEventListener("keydown", function (event) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    var current = viewNames.findIndex(function (name) {
      return element(name + "-tab").getAttribute("aria-selected") === "true";
    });
    var offset = event.key === "ArrowRight" ? 1 : -1;
    var next = (current + offset + viewNames.length) % viewNames.length;
    setView(viewNames[next]);
    element(viewNames[next] + "-tab").focus();
  });
  element("search-input").addEventListener("input", render);
  element("identity-page-size").value = String(identityPageSize);
  element("violation-status-filter").value = violationReviewStatus;
  element("identity-search").addEventListener("input", function () {
    clearTimeout(identitySearchTimer);
    Object.keys(identityRequests).forEach(function (kind) { identityRequests[kind] += 1; });
    identitySearchTimer = setTimeout(function () {
      identityPages = { bindings: 1, suspicious: 1, violations: 1 };
      if (!element("identities-view").hidden) loadIdentities(true);
    }, 250);
  });
  element("identity-page-size").addEventListener("change", function (event) {
    var value = Number(event.target.value);
    identityPageSize = [10, 20, 50].includes(value) ? value : 10;
    event.target.value = String(identityPageSize);
    try {
      window.localStorage.setItem("qqgroup-admin-identity-page-size", String(identityPageSize));
    } catch (_) {
      // Storage can be unavailable in hardened embedded browsers.
    }
    identityPages = { bindings: 1, suspicious: 1, violations: 1 };
    if (!element("identities-view").hidden) loadIdentities(true);
  });
  element("violation-status-filter").addEventListener("change", function (event) {
    violationReviewStatus = ["", "pending", "confirmed", "false_positive"].includes(event.target.value)
      ? event.target.value
      : "";
    identityPages.violations = 1;
    if (!element("identities-view").hidden) loadIdentityKind("violations");
  });
  element("select-visible").addEventListener("change", function (event) {
    var limitReached = false;
    visibleGroups().forEach(function (group) {
      if (!event.target.checked) selected.delete(group.group_openid);
      else if (selected.has(group.group_openid)) return;
      else if (selected.size < BATCH_GROUP_LIMIT) selected.add(group.group_openid);
      else limitReached = true;
    });
    if (limitReached) toast("已选择前 " + BATCH_GROUP_LIMIT + " 个群，请分批处理", true);
    render();
  });
  element("clear-selection-button").addEventListener("click", function () {
    selected.clear();
    render();
  });
  element("batch-edit-button").addEventListener("click", openBatchEditor);
  element("batch-sync-button").addEventListener("click", syncSelectedGroups);
  element("mode").addEventListener("change", updateConditionalFields);
  element("uid-check-enabled").addEventListener("change", updateUidDirectField);
  element("add-keyword-reply").addEventListener("click", function () { addKeywordReply(); });
  element("add-global-keyword-reply").addEventListener("click", function () { addGlobalKeywordReply(); });
  element("global-keyword-form").addEventListener("submit", saveGlobalKeywordReplies);
  element("add-welcome-rule").addEventListener("click", function () { addWelcomeRule(); });
  element("save-welcome-rules").addEventListener("click", saveWelcomeRules);
  element("runtime-form").addEventListener("submit", saveRuntime);
  element("runtime-policy-select").addEventListener("change", function (event) {
    var previousIndex = runtimePolicyIndex;
    try {
      commitCurrentRuntimePolicy();
    } catch (error) {
      event.target.value = String(previousIndex);
      toast(error.message, true);
      return;
    }
    runtimePolicyIndex = Math.max(0, Math.min(runtimePolicies.length - 1, Number(event.target.value) || 0));
    fillRuntimePolicy(runtimePolicies[runtimePolicyIndex]);
    fillRuntimePolicyFields(runtimePolicies[runtimePolicyIndex]);
  });
  element("runtime-policy-add").addEventListener("click", addRuntimePolicy);
  element("runtime-policy-delete").addEventListener("click", deleteRuntimePolicy);
  element("runtime-policy-save").addEventListener("click", saveRuntimePolicies);
  element("runtime-ai-enabled").addEventListener("change", function (event) {
    element("runtime-ai-provider").disabled = !event.target.checked;
    element("runtime-ai-fallback-providers").disabled = !event.target.checked;
    element("runtime-ai-confirm-provider").disabled = !event.target.checked;
    element("runtime-ai-confirm-fallback-providers").disabled = !event.target.checked;
    element("runtime-ai-fallback-up").disabled = !event.target.checked;
    element("runtime-ai-fallback-down").disabled = !event.target.checked;
    element("runtime-ai-confirm-fallback-up").disabled = !event.target.checked;
    element("runtime-ai-confirm-fallback-down").disabled = !event.target.checked;
  });
  element("runtime-ai-fallback-up").addEventListener("click", function () {
    moveSelectedOptions("runtime-ai-fallback-providers", -1);
  });
  element("runtime-ai-fallback-down").addEventListener("click", function () {
    moveSelectedOptions("runtime-ai-fallback-providers", 1);
  });
  element("runtime-ai-confirm-fallback-up").addEventListener("click", function () {
    moveSelectedOptions("runtime-ai-confirm-fallback-providers", -1);
  });
  element("runtime-ai-confirm-fallback-down").addEventListener("click", function () {
    moveSelectedOptions("runtime-ai-confirm-fallback-providers", 1);
  });
  element("runtime-image-ocr-enabled").addEventListener("change", function (event) {
    element("runtime-image-ocr-provider").disabled = !event.target.checked;
  });
  element("start-bilibili-login").addEventListener("click", startBilibiliLogin);
  element("edit-form").addEventListener("submit", save);
  element("batch-edit-form").addEventListener("submit", saveBatch);
  document.addEventListener("invalid", function (event) {
    var rule = event.target.closest && event.target.closest("details.keyword-rule-row");
    if (!rule) return;
    closeKeywordRules(rule.parentElement, rule);
    rule.open = true;
  }, true);
  document.querySelectorAll("[data-controls]").forEach(function (toggle) {
    toggle.addEventListener("change", function () {
      element(toggle.dataset.controls).disabled = !toggle.checked;
    });
  });
  element("close-dialog").addEventListener("click", function () { element("edit-dialog").close(); });
  element("cancel-edit").addEventListener("click", function () { element("edit-dialog").close(); });
  element("close-batch-dialog").addEventListener("click", function () { element("batch-edit-dialog").close(); });
  element("cancel-batch-edit").addEventListener("click", function () { element("batch-edit-dialog").close(); });

  if (bridge && typeof bridge.ready === "function") {
    bridge.ready().then(load).catch(function (error) { toast(error.message, true); });
  } else {
    element("group-rows").innerHTML = '<tr><td class="empty error" colspan="6">插件页面桥接不可用</td></tr>';
  }
})();
