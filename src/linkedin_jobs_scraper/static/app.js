(() => {
  const state = {
    allRecords: [],
    filteredRecords: [],
    currentPage: 1,
    pageSize: 50,
    timePosted: "24h",
    activeRunId: null,
    activeDatasetName: null,
    pollTimer: null,
    modalJdText: "",
    settings: null,
    selectedSettingsDomainId: null,
  };

  const els = {
    // Navigation
    navScraperBtn: document.getElementById("navScraperBtn"),
    navSettingsBtn: document.getElementById("navSettingsBtn"),
    scraperView: document.getElementById("scraperView"),
    settingsView: document.getElementById("settingsView"),
    backToScraperBtn: document.getElementById("backToScraperBtn"),
    openDomainSettingsLink: document.getElementById("openDomainSettingsLink"),

    // Topbar
    datasetSelect: document.getElementById("datasetSelect"),
    refreshDatasetsBtn: document.getElementById("refreshDatasetsBtn"),
    statusBadge: document.getElementById("statusBadge"),
    statusText: document.getElementById("statusText"),

    // Scraper form
    scrapeForm: document.getElementById("scrapeForm"),
    domainSelect: document.getElementById("domainSelect"),
    domainSummaryBox: document.getElementById("domainSummaryBox"),
    domainSummaryStats: document.getElementById("domainSummaryStats"),
    domainSummaryRoles: document.getElementById("domainSummaryRoles"),
    customDomainField: document.getElementById("customDomainField"),
    customDomainInput: document.getElementById("customDomainInput"),
    jobTitleOverride: document.getElementById("jobTitleOverride"),
    numJobs: document.getElementById("numJobs"),
    location: document.getElementById("location"),
    useDomainFilter: document.getElementById("useDomainFilter"),
    easyApply: document.getElementById("easyApply"),
    excludeReposted: document.getElementById("excludeReposted"),
    exactTitleMatch: document.getElementById("exactTitleMatch"),
    outputName: document.getElementById("outputName"),
    liAt: document.getElementById("liAt"),
    startBtn: document.getElementById("startBtn"),
    cancelBtn: document.getElementById("cancelBtn"),
    progressBox: document.getElementById("progressBox"),
    progressCount: document.getElementById("progressCount"),
    progressPct: document.getElementById("progressPct"),
    progressFill: document.getElementById("progressFill"),
    progressMessage: document.getElementById("progressMessage"),

    // KPIs & Filters
    kpiTotal: document.getElementById("kpiTotal"),
    kpiSource: document.getElementById("kpiSource"),
    kpiCompanies: document.getElementById("kpiCompanies"),
    kpiPortals: document.getElementById("kpiPortals"),
    kpiWindow: document.getElementById("kpiWindow"),
    searchFilter: document.getElementById("searchFilter"),
    tierFilter: document.getElementById("tierFilter"),
    typeFilter: document.getElementById("typeFilter"),
    freshnessFilter: document.getElementById("freshnessFilter"),
    linkFilter: document.getElementById("linkFilter"),
    backfillJdBtn: document.getElementById("backfillJdBtn"),
    downloadCsvBtn: document.getElementById("downloadCsvBtn"),
    downloadJsonBtn: document.getElementById("downloadJsonBtn"),
    jobsTbody: document.getElementById("jobsTbody"),
    pageInfo: document.getElementById("pageInfo"),
    pageSizeSelect: document.getElementById("pageSizeSelect"),
    prevPageBtn: document.getElementById("prevPageBtn"),
    nextPageBtn: document.getElementById("nextPageBtn"),
    pageNumber: document.getElementById("pageNumber"),

    // JD Modal
    jdModal: document.getElementById("jdModal"),
    jdModalTitle: document.getElementById("jdModalTitle"),
    jdModalMeta: document.getElementById("jdModalMeta"),
    jdModalBody: document.getElementById("jdModalBody"),
    jdModalLink: document.getElementById("jdModalLink"),
    closeJdModalBtn: document.getElementById("closeJdModalBtn"),
    copyJdBtn: document.getElementById("copyJdBtn"),

    // Settings view
    settingsToast: document.getElementById("settingsToast"),
    saveSettingsBtn: document.getElementById("saveSettingsBtn"),
    resetSettingsBtn: document.getElementById("resetSettingsBtn"),
    domainCountBadge: document.getElementById("domainCountBadge"),
    settingsDomainList: document.getElementById("settingsDomainList"),
    addDomainForm: document.getElementById("addDomainForm"),
    newDomainNameInput: document.getElementById("newDomainNameInput"),
    editorDomainTitle: document.getElementById("editorDomainTitle"),
    editorDomainType: document.getElementById("editorDomainType"),
    deleteDomainBtn: document.getElementById("deleteDomainBtn"),
    editorDomainName: document.getElementById("editorDomainName"),
    editorSearchKeywords: document.getElementById("editorSearchKeywords"),
    listCoreRoles: document.getElementById("listCoreRoles"),
    listRelatedRoles: document.getElementById("listRelatedRoles"),
    listConfirmingSkills: document.getElementById("listConfirmingSkills"),
    listNonRelatedRoles: document.getElementById("listNonRelatedRoles"),
    countCoreRoles: document.getElementById("countCoreRoles"),
    countRelatedRoles: document.getElementById("countRelatedRoles"),
    countConfirmingSkills: document.getElementById("countConfirmingSkills"),
    countNonRelatedRoles: document.getElementById("countNonRelatedRoles"),
    inputCoreRoles: document.getElementById("inputCoreRoles"),
    inputRelatedRoles: document.getElementById("inputRelatedRoles"),
    inputConfirmingSkills: document.getElementById("inputConfirmingSkills"),
    inputNonRelatedRoles: document.getElementById("inputNonRelatedRoles"),

    // Universal rules checkboxes
    ruleRejectDirector: document.getElementById("ruleRejectDirector"),
    ruleRejectPrincipal: document.getElementById("ruleRejectPrincipal"),
    ruleRejectManager: document.getElementById("ruleRejectManager"),
    ruleRejectIntern: document.getElementById("ruleRejectIntern"),
    ruleDedupe: document.getElementById("ruleDedupe"),
    ruleEnforce24h: document.getElementById("ruleEnforce24h"),
    ruleUsaOnly: document.getElementById("ruleUsaOnly"),
    ruleRequireSkills: document.getElementById("ruleRequireSkills"),
    ruleIncludeTesting: document.getElementById("ruleIncludeTesting"),
    ruleIncludeCloudPm: document.getElementById("ruleIncludeCloudPm"),
    ruleAllowCloudSec: document.getElementById("ruleAllowCloudSec"),
    ruleMinScore: document.getElementById("ruleMinScore"),
  };

  const TIME_LABELS = {
    "24h": "Last 24h",
    week: "Past Week",
    month: "Past Month",
    any: "Any Time",
  };

  function isPortalLink(url) {
    return Boolean(url) && !url.includes("linkedin.com/jobs/view/");
  }

  function setStatus(kind, text) {
    els.statusBadge.className = `status-pill status-${kind}`;
    els.statusText.textContent = text;
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function switchView(viewName) {
    const isSettings = viewName === "settings";
    els.scraperView.hidden = isSettings;
    els.settingsView.hidden = !isSettings;
    els.navScraperBtn.classList.toggle("active", !isSettings);
    els.navSettingsBtn.classList.toggle("active", isSettings);
    if (isSettings && state.settings) {
      const selected = els.domainSelect.value;
      if (selected && selected !== "custom") {
        if (state.settings.domains.some((d) => d.id === selected)) {
          state.selectedSettingsDomainId = selected;
        } else {
          const grpMembers = getGroupProfiles(selected);
          if (grpMembers.length > 0) {
            state.selectedSettingsDomainId = grpMembers[0].id;
          }
        }
      }
      renderSettingsPage();
    }
  }

  function showSettingsToast(msg) {
    els.settingsToast.textContent = msg;
    els.settingsToast.hidden = false;
    setTimeout(() => {
      els.settingsToast.hidden = true;
    }, 2200);
  }

  function getSelectedDomainProfile(domainId) {
    if (!state.settings || !domainId || domainId === "custom") return null;
    return state.settings.domains.find((d) => d.id === domainId) || null;
  }

  function getGroupProfiles(domainId) {
    if (!state.settings || !domainId || domainId === "custom") return [];
    const key = domainId.trim().toLowerCase();
    return state.settings.domains.filter((d) => (d.group || "").trim().toLowerCase() === key);
  }

  function populateDomainDropdown() {
    if (!state.settings) return;
    const prev = els.domainSelect.value || "analyst";
    els.domainSelect.innerHTML = "";

    const grouped = new Map();
    const ungrouped = [];
    for (const dom of state.settings.domains) {
      const grp = (dom.group || "").trim();
      if (grp) {
        if (!grouped.has(grp)) grouped.set(grp, []);
        grouped.get(grp).push(dom);
      } else {
        ungrouped.push(dom);
      }
    }

    for (const [groupName, members] of grouped.entries()) {
      const og = document.createElement("optgroup");
      og.label = groupName;
      const allOpt = document.createElement("option");
      allOpt.value = groupName.toLowerCase();
      allOpt.textContent = `${groupName} (All: ${members.map((m) => m.name).join(" + ")})`;
      og.appendChild(allOpt);
      for (const dom of members) {
        const opt = document.createElement("option");
        opt.value = dom.id;
        opt.textContent = dom.name;
        og.appendChild(opt);
      }
      els.domainSelect.appendChild(og);
    }

    if (ungrouped.length > 0) {
      const og = document.createElement("optgroup");
      og.label = "Development & Tech";
      for (const dom of ungrouped) {
        const opt = document.createElement("option");
        opt.value = dom.id;
        opt.textContent = dom.name;
        og.appendChild(opt);
      }
      els.domainSelect.appendChild(og);
    }

    const customOpt = document.createElement("option");
    customOpt.value = "custom";
    customOpt.textContent = "Custom Domain (Enter Manually)...";
    els.domainSelect.appendChild(customOpt);

    const allValidValues = Array.from(els.domainSelect.options).map((o) => o.value);
    if (allValidValues.includes(prev)) {
      els.domainSelect.value = prev;
    } else if (allValidValues.includes("analyst")) {
      els.domainSelect.value = "analyst";
    } else if (state.settings.domains.length > 0) {
      els.domainSelect.value = state.settings.domains[0].id;
    }
    updateDomainControlState();
  }

  function updateDomainControlState() {
    const selectedId = els.domainSelect.value;
    const isCustom = selectedId === "custom";
    els.customDomainField.hidden = !isCustom;
    els.customDomainInput.required = isCustom;

    const groupMembers = getGroupProfiles(selectedId);
    if (groupMembers.length > 0) {
      els.openDomainSettingsLink.hidden = false;
      els.domainSummaryBox.hidden = false;
      const coreCount = groupMembers.reduce((s, d) => s + d.core_roles.length, 0);
      const relCount = groupMembers.reduce((s, d) => s + d.related_roles.length, 0);
      const skillCount = groupMembers.reduce((s, d) => s + d.confirming_skills.length, 0);
      const rejCount = groupMembers.reduce((s, d) => s + d.non_related_roles.length, 0);
      els.domainSummaryStats.textContent =
        `${groupMembers.map((m) => m.name).join(" + ")} · ${coreCount} Core · ${relCount} Related · ${skillCount} Skills · ${rejCount} Rejected`;
      const combinedCore = groupMembers.flatMap((m) => m.core_roles);
      const preview = combinedCore.slice(0, 6);
      if (combinedCore.length > 6) preview.push(`+${combinedCore.length - 6} more`);
      els.domainSummaryRoles.innerHTML = preview
        .map((r) => `<span class="mini-role-tag">${escapeHtml(r)}</span>`)
        .join("");
      return;
    }

    const profile = getSelectedDomainProfile(selectedId);
    if (!profile) {
      els.domainSummaryBox.hidden = true;
      els.openDomainSettingsLink.hidden = isCustom;
      return;
    }

    els.openDomainSettingsLink.hidden = false;
    els.domainSummaryBox.hidden = false;
    els.domainSummaryStats.textContent =
      `${profile.core_roles.length} Core · ${profile.related_roles.length} Related · ${profile.confirming_skills.length} Skills · ${profile.non_related_roles.length} Rejected`;

    const previewRoles = [...profile.core_roles.slice(0, 5)];
    if (profile.core_roles.length > 5) {
      previewRoles.push(`+${profile.core_roles.length - 5} more`);
    }
    els.domainSummaryRoles.innerHTML = previewRoles
      .map((r) => `<span class="mini-role-tag">${escapeHtml(r)}</span>`)
      .join("");
  }

  async function fetchSettings() {
    const resp = await fetch("/api/settings");
    if (!resp.ok) return;
    state.settings = await resp.json();
    if (!state.selectedSettingsDomainId && state.settings.domains.length > 0) {
      state.selectedSettingsDomainId = state.settings.domains[0].id;
    }
    populateDomainDropdown();
    if (!els.settingsView.hidden) {
      renderSettingsPage();
    }
  }

  function syncRulesFromInputs() {
    if (!state.settings) return;
    const r = state.settings.rules;
    r.reject_director_plus = els.ruleRejectDirector.checked;
    r.reject_principal = els.ruleRejectPrincipal.checked;
    r.reject_manager = els.ruleRejectManager.checked;
    r.reject_intern_trainee = els.ruleRejectIntern.checked;
    r.dedupe_by_company_title_location = els.ruleDedupe.checked;
    r.enforce_24h_age = els.ruleEnforce24h.checked;
    r.usa_only = els.ruleUsaOnly.checked;
    r.require_confirming_skills = els.ruleRequireSkills.checked;
    r.include_testing_roles = els.ruleIncludeTesting.checked;
    r.include_cloud_pm = els.ruleIncludeCloudPm.checked;
    r.allow_cloud_security_in_cloud = els.ruleAllowCloudSec.checked;
    r.min_quality_score = Math.max(0, Math.min(150, Number(els.ruleMinScore.value) || 75));
  }

  function renderTagList(containerEl, countEl, items, fieldName, isReject = false) {
    countEl.textContent = `${items.length}`;
    if (items.length === 0) {
      containerEl.innerHTML = `<span class="hint">None configured</span>`;
      return;
    }
    containerEl.innerHTML = items
      .map(
        (item, idx) => `
          <span class="role-tag ${isReject ? "reject-tag" : ""}">
            <span>${escapeHtml(item)}</span>
            <button type="button" class="tag-remove" data-field="${fieldName}" data-idx="${idx}" title="Remove">&times;</button>
          </span>
        `
      )
      .join("");
  }

  function renderSettingsPage() {
    if (!state.settings) return;
    const domains = state.settings.domains || [];
    els.domainCountBadge.textContent = `${domains.length}`;

    if (!domains.some((d) => d.id === state.selectedSettingsDomainId) && domains.length > 0) {
      state.selectedSettingsDomainId = domains[0].id;
    }

    const renderDomainItem = (dom, isGrouped) => {
      const active = dom.id === state.selectedSettingsDomainId ? "active" : "";
      const grpCls = isGrouped ? "grouped" : "";
      return `
        <button type="button" class="domain-item-btn ${grpCls} ${active}" data-domain-id="${escapeHtml(dom.id)}">
          <div>
            <div class="domain-item-name">${escapeHtml(dom.name)}</div>
            <div class="domain-item-meta">Core: ${dom.core_roles.length} · Related: ${dom.related_roles.length} · Blocked: ${dom.non_related_roles.length}</div>
          </div>
          <span class="hint">${dom.is_builtin ? "Guide" : "Custom"}</span>
        </button>
      `;
    };

    const renderedGroups = new Set();
    const listHtml = [];
    for (const dom of domains) {
      const grp = (dom.group || "").trim();
      if (grp) {
        if (!renderedGroups.has(grp)) {
          renderedGroups.add(grp);
          listHtml.push(`<div class="domain-group-header">${escapeHtml(grp)}</div>`);
          for (const member of domains.filter((d) => (d.group || "").trim() === grp)) {
            listHtml.push(renderDomainItem(member, true));
          }
        }
      } else {
        listHtml.push(renderDomainItem(dom, false));
      }
    }
    els.settingsDomainList.innerHTML = listHtml.join("");

    const rules = state.settings.rules;
    els.ruleRejectDirector.checked = Boolean(rules.reject_director_plus);
    els.ruleRejectPrincipal.checked = Boolean(rules.reject_principal);
    els.ruleRejectManager.checked = Boolean(rules.reject_manager);
    els.ruleRejectIntern.checked = Boolean(rules.reject_intern_trainee);
    els.ruleDedupe.checked = Boolean(rules.dedupe_by_company_title_location);
    els.ruleEnforce24h.checked = Boolean(rules.enforce_24h_age);
    els.ruleUsaOnly.checked = Boolean(rules.usa_only);
    els.ruleRequireSkills.checked = Boolean(rules.require_confirming_skills);
    els.ruleIncludeTesting.checked = Boolean(rules.include_testing_roles);
    els.ruleIncludeCloudPm.checked = Boolean(rules.include_cloud_pm);
    els.ruleAllowCloudSec.checked = Boolean(rules.allow_cloud_security_in_cloud);
    els.ruleMinScore.value = rules.min_quality_score ?? 75;

    const currentDom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (!currentDom) return;

    els.editorDomainTitle.textContent = currentDom.name;
    els.editorDomainType.textContent = currentDom.is_builtin
      ? "Built-in Job Scraping Guide Domain"
      : "Custom Domain";
    els.deleteDomainBtn.hidden = Boolean(currentDom.is_builtin);
    els.editorDomainName.value = currentDom.name;
    els.editorSearchKeywords.value = currentDom.search_keywords;

    renderTagList(els.listCoreRoles, els.countCoreRoles, currentDom.core_roles, "core_roles");
    renderTagList(els.listRelatedRoles, els.countRelatedRoles, currentDom.related_roles, "related_roles");
    renderTagList(
      els.listConfirmingSkills,
      els.countConfirmingSkills,
      currentDom.confirming_skills,
      "confirming_skills"
    );
    renderTagList(
      els.listNonRelatedRoles,
      els.countNonRelatedRoles,
      currentDom.non_related_roles,
      "non_related_roles",
      true
    );
  }

  function addTagToCurrentDomain(fieldName, inputEl) {
    const val = inputEl.value.trim();
    if (!val) return;
    const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (!dom) return;
    const list = dom[fieldName];
    if (!list.some((item) => item.toLowerCase() === val.toLowerCase())) {
      list.push(val);
    }
    inputEl.value = "";
    renderSettingsPage();
    populateDomainDropdown();
  }

  async function saveCurrentSettings() {
    if (!state.settings) return;
    syncRulesFromInputs();
    const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (dom) {
      const nameVal = els.editorDomainName.value.trim();
      const kwVal = els.editorSearchKeywords.value.trim();
      if (nameVal) dom.name = nameVal;
      if (kwVal) dom.search_keywords = kwVal;
    }

    const resp = await fetch("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state.settings),
    });
    if (!resp.ok) {
      showSettingsToast("Save failed");
      return;
    }
    state.settings = await resp.json();
    populateDomainDropdown();
    renderSettingsPage();
    showSettingsToast("Settings saved!");
  }

  function updateKpis(sourceLabel, timeLabel) {
    const records = state.allRecords;
    const companies = new Set(records.map((r) => (r.company || "").trim()).filter(Boolean));
    const withJd = records.filter((r) => Boolean((r.jd || "").trim())).length;

    els.kpiTotal.textContent = records.length.toLocaleString();
    els.kpiSource.textContent = sourceLabel || "Active workspace";
    els.kpiCompanies.textContent = companies.size.toLocaleString();
    els.kpiPortals.textContent = withJd.toLocaleString();
    if (timeLabel) {
      els.kpiWindow.textContent = timeLabel;
    }

    const canDownload = records.length > 0 && (state.activeRunId || state.activeDatasetName);
    els.downloadCsvBtn.disabled = !canDownload;
    els.downloadJsonBtn.disabled = !canDownload;
    const missingJdCount = records.length - withJd;
    els.backfillJdBtn.disabled = !(state.activeDatasetName && missingJdCount > 0 && !state.activeRunId);
  }

  function priorityScore(rec, maxRealId) {
    const numId = /^\d+$/.test(String(rec.jobid || "")) ? Number(rec.jobid) : 0;
    const implicitRepost = maxRealId >= 1000000000 && numId > 0 && (maxRealId - numId) > 3500000;
    const reposted = Boolean(rec.is_reposted) || implicitRepost;
    const count = typeof rec.applicant_count === "number" ? rec.applicant_count : null;
    const early = Boolean(rec.is_early_applicant) || (count !== null && count < 25);
    let tier = 2;
    if (early) tier = 0;
    else if (count !== null && count <= 100) tier = 1;
    else if (count !== null && count > 100) tier = 3;
    return {
      reposted: reposted ? 1 : 0,
      tier,
      count: count !== null ? count : 999999,
      earlyTie: rec.is_early_applicant ? 0 : 1,
      numId,
      isRepostedFlag: reposted,
    };
  }

  function applyFilters() {
    const q = els.searchFilter.value.trim().toLowerCase();
    const tierVal = els.tierFilter.value;
    const typeVal = els.typeFilter.value;
    const freshVal = els.freshnessFilter.value;
    const linkVal = els.linkFilter.value;

    let maxRealId = 0;
    for (const r of state.allRecords) {
      if (/^\d+$/.test(String(r.jobid || ""))) {
        const n = Number(r.jobid);
        if (n > maxRealId) maxRealId = n;
      }
    }

    const filtered = state.allRecords.filter((rec) => {
      const score = priorityScore(rec, maxRealId);
      if (q) {
        const skillsText = Array.isArray(rec.matched_skills) ? rec.matched_skills.join(" ") : "";
        const hay = `${rec.jobid} ${rec.title} ${rec.company} ${rec.location} ${rec.domain || ""} ${rec.role_tier || ""} ${skillsText} ${rec.posted_time || ""} ${rec.applicants || ""} ${rec.jd || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (tierVal && rec.role_tier !== tierVal) {
        return false;
      }
      if (typeVal) {
        if (typeVal === "N/A") {
          if (rec.type !== "N/A") return false;
        } else if (!String(rec.type || "").toLowerCase().includes(typeVal.toLowerCase())) {
          return false;
        }
      }
      if (freshVal === "fresh" && score.isRepostedFlag) return false;
      if (freshVal === "reposted" && !score.isRepostedFlag) return false;
      if (freshVal === "early") {
        const count = typeof rec.applicant_count === "number" ? rec.applicant_count : null;
        if (score.isRepostedFlag || !(rec.is_early_applicant || (count !== null && count < 25))) {
          return false;
        }
      }
      if (linkVal === "portal" && !isPortalLink(rec.job_link)) return false;
      if (linkVal === "linkedin" && isPortalLink(rec.job_link)) return false;
      return true;
    });

    filtered.sort((a, b) => {
      const sa = priorityScore(a, maxRealId);
      const sb = priorityScore(b, maxRealId);
      if (sa.reposted !== sb.reposted) return sa.reposted - sb.reposted;
      if (sa.tier !== sb.tier) return sa.tier - sb.tier;
      if (sa.count !== sb.count) return sa.count - sb.count;
      if (sa.earlyTie !== sb.earlyTie) return sa.earlyTie - sb.earlyTie;
      return sb.numId - sa.numId;
    });

    state.filteredRecords = filtered;
    state.currentPage = 1;
    renderTable();
  }

  function renderTable() {
    const total = state.filteredRecords.length;
    const totalPages = Math.max(1, Math.ceil(total / state.pageSize));
    if (state.currentPage > totalPages) state.currentPage = totalPages;

    const startIdx = (state.currentPage - 1) * state.pageSize;
    const slice = state.filteredRecords.slice(startIdx, startIdx + state.pageSize);

    if (slice.length === 0) {
      els.jobsTbody.innerHTML = `
        <tr>
          <td colspan="5" class="empty-state">
            ${state.allRecords.length ? "No jobs match your current filters." : "No records loaded yet."}
          </td>
        </tr>
      `;
    } else {
      els.jobsTbody.innerHTML = slice
        .map((rec, offset) => {
          const idx = startIdx + offset;
          const portal = isPortalLink(rec.job_link);
          const linkLabel = portal ? "Company Portal" : "LinkedIn";
          const linkClass = portal ? "link-btn portal" : "link-btn linkedin";
          const jdText = (rec.jd || "").trim();
          const jdPreview = jdText ? escapeHtml(jdText) : "<em>No JD fetched</em>";

          const tierBadge = rec.role_tier
            ? `<span class="meta-pill ${rec.role_tier === "Core" ? "tier-core" : "tier-related"}">${escapeHtml(rec.role_tier)}</span>`
            : "";
          const scoreBadge = typeof rec.quality_score === "number"
            ? `<span class="meta-pill score">Score ${rec.quality_score}</span>`
            : "";
          const domainBadge = rec.domain
            ? `<span class="meta-pill domain">${escapeHtml(rec.domain)}</span>`
            : "";
          const freshBadge = rec.is_reposted
            ? `<span class="meta-pill repost">Reposted</span>`
            : `<span class="meta-pill fresh">Fresh</span>`;
          const appBadge = rec.applicants
            ? `<span class="meta-pill ${rec.is_early_applicant ? "early" : "apps"}">${escapeHtml(rec.applicants)}</span>`
            : "";
          const timeBadge = rec.posted_time
            ? `<span class="meta-pill time">${escapeHtml(rec.posted_time)}</span>`
            : "";
          const skillsLine = Array.isArray(rec.matched_skills) && rec.matched_skills.length
            ? `<div class="skills-line">Skills: ${escapeHtml(rec.matched_skills.join(", "))}</div>`
            : "";

          return `
            <tr>
              <td>
                <div class="job-title-cell">${escapeHtml(rec.title)}</div>
                <div class="job-company-cell mono">#${escapeHtml(rec.jobid)}${rec.type && rec.type !== "N/A" ? ` · ${escapeHtml(rec.type)}` : ""}</div>
                <div class="meta-pills">${tierBadge}${scoreBadge}${domainBadge}${freshBadge}${appBadge}${timeBadge}</div>
                ${skillsLine}
              </td>
              <td>${escapeHtml(rec.company)}</td>
              <td>${escapeHtml(rec.location)}</td>
              <td>
                <a class="${linkClass}" href="${escapeHtml(rec.job_link)}" target="_blank" rel="noopener noreferrer">
                  ${linkLabel} &#8599;
                </a>
              </td>
              <td>
                <div class="jd-cell">
                  <span class="jd-snippet">${jdPreview}</span>
                  ${jdText ? `<button type="button" class="btn btn-ghost view-jd-btn" data-idx="${idx}">View</button>` : ""}
                </div>
              </td>
            </tr>
          `;
        })
        .join("");
    }

    const from = total === 0 ? 0 : startIdx + 1;
    const to = Math.min(startIdx + slice.length, total);
    els.pageInfo.textContent = `Showing ${from.toLocaleString()}–${to.toLocaleString()} of ${total.toLocaleString()} results`;
    els.pageNumber.textContent = `${state.currentPage} / ${totalPages}`;
    els.prevPageBtn.disabled = state.currentPage <= 1;
    els.nextPageBtn.disabled = state.currentPage >= totalPages;
  }

  async function refreshDatasets(autoLoadFirst = false, selectName = null) {
    const resp = await fetch("/api/datasets");
    if (!resp.ok) return;
    const list = await resp.json();

    const prev = selectName || els.datasetSelect.value;
    els.datasetSelect.innerHTML = `<option value="">Select saved dataset (${list.length})...</option>`;
    for (const ds of list) {
      const opt = document.createElement("option");
      opt.value = ds.name;
      opt.textContent = `${ds.name} (${ds.count.toLocaleString()} jobs)`;
      els.datasetSelect.appendChild(opt);
    }

    if (prev && list.some((d) => d.name === prev)) {
      els.datasetSelect.value = prev;
    } else if (autoLoadFirst && list.length > 0 && state.allRecords.length === 0) {
      els.datasetSelect.value = list[0].name;
      await loadDataset(list[0].name);
    }
  }

  async function loadDataset(filename) {
    if (!filename) return;
    const resp = await fetch(`/api/datasets/${encodeURIComponent(filename)}`);
    if (!resp.ok) return;
    const payload = await resp.json();
    state.activeRunId = null;
    state.activeDatasetName = filename;
    state.allRecords = payload.records || [];
    updateKpis(`Loaded: ${filename}`, "Saved Dataset");
    applyFilters();
    setStatus("completed", `Loaded ${state.allRecords.length.toLocaleString()} jobs`);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  async function pollRun(runId) {
    const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}?preview=100`);
    if (!resp.ok) return;
    const data = await resp.json();

    const pct = data.target > 0 ? Math.min(100, Math.round((data.collected / data.target) * 100)) : 0;
    els.progressCount.textContent = `${data.collected.toLocaleString()} / ${data.target.toLocaleString()}`;
    els.progressPct.textContent = `${pct}%`;
    els.progressFill.style.width = `${pct}%`;
    els.progressMessage.textContent = data.progress || "Working...";

    if (Array.isArray(data.records)) {
      state.allRecords = data.records;
      updateKpis(`Live run: ${data.output_name}`, TIME_LABELS[data.time_posted] || "Last 24h");
      applyFilters();
    }

    if (data.status !== "running") {
      stopPolling();
      els.startBtn.disabled = false;
      els.cancelBtn.hidden = true;
      state.activeDatasetName = `${data.output_name}.json`;
      state.activeRunId = null;
      updateKpis(`Saved: ${data.output_name}.json`, TIME_LABELS[data.time_posted] || "Last 24h");
      if (data.status === "completed") {
        setStatus("completed", `Completed (${data.collected.toLocaleString()} jobs)`);
      } else if (data.status === "cancelled") {
        setStatus("idle", `Stopped (${data.collected.toLocaleString()} saved)`);
      } else {
        setStatus("failed", "Failed");
      }
      await refreshDatasets(false, `${data.output_name}.json`);
    }
  }

  // Navigation events
  els.navScraperBtn.addEventListener("click", () => switchView("scraper"));
  els.navSettingsBtn.addEventListener("click", () => switchView("settings"));
  els.backToScraperBtn.addEventListener("click", () => switchView("scraper"));
  els.openDomainSettingsLink.addEventListener("click", () => switchView("settings"));

  // Domain dropdown events
  els.domainSelect.addEventListener("change", updateDomainControlState);

  // Settings view events
  els.settingsDomainList.addEventListener("click", (e) => {
    const btn = e.target.closest(".domain-item-btn[data-domain-id]");
    if (!btn) return;
    state.selectedSettingsDomainId = btn.dataset.domainId;
    renderSettingsPage();
  });

  els.editorDomainName.addEventListener("input", () => {
    const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (dom) {
      dom.name = els.editorDomainName.value;
      els.editorDomainTitle.textContent = dom.name || "Domain";
    }
  });

  els.editorSearchKeywords.addEventListener("input", () => {
    const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (dom) {
      dom.search_keywords = els.editorSearchKeywords.value;
    }
  });

  document.querySelector(".settings-editor").addEventListener("click", (e) => {
    const rmBtn = e.target.closest(".tag-remove[data-field][data-idx]");
    if (rmBtn) {
      const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
      if (!dom) return;
      const field = rmBtn.dataset.field;
      const idx = Number(rmBtn.dataset.idx);
      if (Array.isArray(dom[field])) {
        dom[field].splice(idx, 1);
        renderSettingsPage();
        populateDomainDropdown();
      }
      return;
    }

    const addBtn = e.target.closest(".add-tag-btn[data-field]");
    if (addBtn) {
      const field = addBtn.dataset.field;
      const inputMap = {
        core_roles: els.inputCoreRoles,
        related_roles: els.inputRelatedRoles,
        confirming_skills: els.inputConfirmingSkills,
        non_related_roles: els.inputNonRelatedRoles,
      };
      if (inputMap[field]) {
        addTagToCurrentDomain(field, inputMap[field]);
      }
    }
  });

  [
    [els.inputCoreRoles, "core_roles"],
    [els.inputRelatedRoles, "related_roles"],
    [els.inputConfirmingSkills, "confirming_skills"],
    [els.inputNonRelatedRoles, "non_related_roles"],
  ].forEach(([inputEl, field]) => {
    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        addTagToCurrentDomain(field, inputEl);
      }
    });
  });

  els.addDomainForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = els.newDomainNameInput.value.trim();
    if (!name) return;
    const resp = await fetch("/api/domains", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, search_keywords: name, core_roles: [name] }),
    });
    if (!resp.ok) return;
    const data = await resp.json();
    state.settings = data.settings;
    state.selectedSettingsDomainId = data.domain.id;
    els.newDomainNameInput.value = "";
    populateDomainDropdown();
    renderSettingsPage();
    showSettingsToast(`Added "${data.domain.name}"`);
  });

  els.deleteDomainBtn.addEventListener("click", async () => {
    const dom = getSelectedDomainProfile(state.selectedSettingsDomainId);
    if (!dom || dom.is_builtin) return;
    const resp = await fetch(`/api/domains/${encodeURIComponent(dom.id)}`, {
      method: "DELETE",
    });
    if (!resp.ok) return;
    state.settings = await resp.json();
    state.selectedSettingsDomainId = state.settings.domains[0]?.id || null;
    populateDomainDropdown();
    renderSettingsPage();
    showSettingsToast("Domain deleted");
  });

  els.saveSettingsBtn.addEventListener("click", saveCurrentSettings);

  els.resetSettingsBtn.addEventListener("click", async () => {
    const resp = await fetch("/api/settings/reset", { method: "POST" });
    if (!resp.ok) return;
    state.settings = await resp.json();
    state.selectedSettingsDomainId = state.settings.domains[0]?.id || null;
    populateDomainDropdown();
    renderSettingsPage();
    showSettingsToast("Reset to guide defaults");
  });

  // Scraper form bindings
  document.querySelectorAll(".chip[data-count]").forEach((btn) => {
    btn.addEventListener("click", () => {
      els.numJobs.value = btn.dataset.count;
    });
  });

  document.querySelectorAll("#timePostedGroup .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#timePostedGroup .seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.timePosted = btn.dataset.time;
      els.kpiWindow.textContent = TIME_LABELS[state.timePosted] || "Last 24h";
    });
  });

  els.datasetSelect.addEventListener("change", () => {
    if (els.datasetSelect.value) {
      loadDataset(els.datasetSelect.value);
    }
  });

  els.refreshDatasetsBtn.addEventListener("click", () => {
    refreshDatasets(false);
  });

  els.scrapeForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    stopPolling();

    const domainId = els.domainSelect.value;
    const isCustom = domainId === "custom";
    const customDomain = els.customDomainInput.value.trim();
    const overrideTitle = els.jobTitleOverride.value.trim();
    const selectedProfile = getSelectedDomainProfile(domainId);
    const groupMembers = getGroupProfiles(domainId);

    const jobTitle = isCustom
      ? customDomain
      : (overrideTitle || selectedProfile?.search_keywords || groupMembers[0]?.group || "Analyst");

    const payload = {
      job_title: jobTitle,
      domain_id: domainId,
      custom_domain: isCustom ? customDomain : null,
      use_domain_filter: els.useDomainFilter.checked,
      num_jobs: Number(els.numJobs.value),
      location: els.location.value.trim(),
      easy_apply: els.easyApply.checked,
      exclude_easy_apply: !els.easyApply.checked,
      time_posted: state.timePosted,
      sort_by: "recent",
      prioritize_fresh: true,
      exclude_reposted: els.excludeReposted.checked,
      exact_title_match: els.exactTitleMatch.checked,
      output_name: els.outputName.value.trim() || null,
      li_at: els.liAt.value.trim() || null,
    };

    els.startBtn.disabled = true;
    els.cancelBtn.hidden = false;
    els.progressBox.hidden = false;
    els.progressCount.textContent = `0 / ${payload.num_jobs.toLocaleString()}`;
    els.progressPct.textContent = "0%";
    els.progressFill.style.width = "0%";
    els.progressMessage.textContent = "Starting scraper...";
    setStatus("running", "Scraping...");

    const resp = await fetch("/api/scrape", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (!resp.ok) {
      els.startBtn.disabled = false;
      els.cancelBtn.hidden = true;
      setStatus("failed", "Invalid request");
      els.progressMessage.textContent = await resp.text();
      return;
    }

    const started = await resp.json();
    state.activeRunId = started.run_id;
    state.activeDatasetName = null;
    state.allRecords = [];
    applyFilters();

    await pollRun(started.run_id);
    state.pollTimer = setInterval(() => pollRun(started.run_id), 1500);
  });

  els.cancelBtn.addEventListener("click", async () => {
    if (!state.activeRunId) return;
    els.cancelBtn.disabled = true;
    await fetch(`/api/runs/${encodeURIComponent(state.activeRunId)}/cancel`, { method: "POST" });
    els.cancelBtn.disabled = false;
    await pollRun(state.activeRunId);
  });

  els.searchFilter.addEventListener("input", applyFilters);
  els.tierFilter.addEventListener("change", applyFilters);
  els.typeFilter.addEventListener("change", applyFilters);
  els.freshnessFilter.addEventListener("change", applyFilters);
  els.linkFilter.addEventListener("change", applyFilters);

  els.pageSizeSelect.addEventListener("change", () => {
    state.pageSize = Number(els.pageSizeSelect.value);
    state.currentPage = 1;
    renderTable();
  });

  els.prevPageBtn.addEventListener("click", () => {
    if (state.currentPage > 1) {
      state.currentPage -= 1;
      renderTable();
    }
  });

  els.nextPageBtn.addEventListener("click", () => {
    const totalPages = Math.max(1, Math.ceil(state.filteredRecords.length / state.pageSize));
    if (state.currentPage < totalPages) {
      state.currentPage += 1;
      renderTable();
    }
  });

  els.jobsTbody.addEventListener("click", (e) => {
    const btn = e.target.closest(".view-jd-btn[data-idx]");
    if (!btn) return;
    const rec = state.filteredRecords[Number(btn.dataset.idx)];
    if (!rec) return;
    state.modalJdText = rec.jd || "";
    els.jdModalTitle.textContent = rec.title || "Job Description";
    const metaParts = [rec.company, rec.location];
    if (rec.domain) metaParts.push(rec.domain);
    if (rec.role_tier) metaParts.push(`${rec.role_tier} Match`);
    if (typeof rec.quality_score === "number") metaParts.push(`Score ${rec.quality_score}`);
    els.jdModalMeta.textContent = metaParts.filter(Boolean).join(" • ");
    els.jdModalBody.textContent = state.modalJdText || "No job description available.";
    els.jdModalLink.href = rec.job_link || "#";
    els.jdModal.hidden = false;
  });

  els.closeJdModalBtn.addEventListener("click", () => {
    els.jdModal.hidden = true;
  });

  els.jdModal.addEventListener("click", (e) => {
    if (e.target === els.jdModal) {
      els.jdModal.hidden = true;
    }
  });

  els.copyJdBtn.addEventListener("click", async () => {
    if (!state.modalJdText) return;
    try {
      await navigator.clipboard.writeText(state.modalJdText);
      els.copyJdBtn.textContent = "Copied!";
      setTimeout(() => {
        els.copyJdBtn.textContent = "Copy JD";
      }, 1000);
    } catch {
      // Ignore clipboard permission errors.
    }
  });

  function triggerDownload(fmt) {
    if (state.activeRunId) {
      window.location.href = `/api/runs/${encodeURIComponent(state.activeRunId)}/download/${fmt}`;
    } else if (state.activeDatasetName) {
      window.location.href = `/api/datasets/${encodeURIComponent(state.activeDatasetName)}/download/${fmt}`;
    }
  }

  els.downloadCsvBtn.addEventListener("click", () => triggerDownload("csv"));
  els.downloadJsonBtn.addEventListener("click", () => triggerDownload("json"));

  els.backfillJdBtn.addEventListener("click", async () => {
    if (!state.activeDatasetName) return;
    stopPolling();
    els.startBtn.disabled = true;
    els.backfillJdBtn.disabled = true;
    els.cancelBtn.hidden = false;
    els.progressBox.hidden = false;
    els.progressCount.textContent = `0 / ${state.allRecords.length.toLocaleString()}`;
    els.progressPct.textContent = "0%";
    els.progressFill.style.width = "0%";
    els.progressMessage.textContent = `Fetching missing JDs for ${state.activeDatasetName}...`;
    setStatus("running", "Fetching JDs...");

    const resp = await fetch(`/api/datasets/${encodeURIComponent(state.activeDatasetName)}/backfill-jd`, {
      method: "POST",
    });
    if (!resp.ok) {
      els.startBtn.disabled = false;
      els.cancelBtn.hidden = true;
      setStatus("failed", "Backfill failed");
      els.progressMessage.textContent = await resp.text();
      return;
    }

    const started = await resp.json();
    state.activeRunId = started.run_id;
    await pollRun(started.run_id);
    state.pollTimer = setInterval(() => pollRun(started.run_id), 1500);
  });

  // Initialize
  fetchSettings();
  refreshDatasets(true);
})();
