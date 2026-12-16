(() => {
  "use strict";

  const state = {
    status: null,
    dashboard: null,
    review: null,
    transactions: null,
    advisorHealth: null,
    advisorOllamaStatus: null,
    advisorNetWorth: null,
    advisorManualBalances: null,
    advisorPayroll: null,
    advisorDebtPlan: null,
    advisorSubscriptions: null,
    advisorBudgets: null,
    advisorPreview: null,
    categoryMap: new Map(),
    activeTab: "cockpit",
    activePeriod: "30d",
    selectedReviewIndex: 0,
    privacyBlur: false,
    unlockMeta: null,
    scanning: false,
    uploading: false,
    reapplying: false,
    creatingBackup: false,
    txExporting: false,
    chatOpen: false,
    chatBusy: false,
    chatSelectedModel: "",
    chatMessages: [],
    alerts: { items: [], open: false, error: null },
    forecast: { days: 30, data: null, error: null },
    holderReview: { items: [], error: null, loading: true },
    accountReview: { items: [], accounts: [], error: null, loading: true },
    // Bumped on lock: a response that arrives after locking is dropped.
    lockEpoch: 0,
    // Mode of the last Inbox scan; an assigned file follows it (absorb archives it).
    lastScanMode: "retain",
    people: [],
    budget: { month: "", mode: null, data: null, error: null, loading: false },
    goals: { items: [], error: null, showArchived: false, editingId: null },
    tags: [],
    txExpanded: new Set(),
  };

  const els = {
    screenLoading: document.getElementById("screen-loading"),
    screenInit: document.getElementById("screen-init"),
    screenUnlock: document.getElementById("screen-unlock"),
    screenMain: document.getElementById("screen-main"),

    initFormPanel: document.getElementById("init-form-panel"),
    initRecoveryPanel: document.getElementById("init-recovery-panel"),
    formInit: document.getElementById("form-init"),
    initPassphrase: document.getElementById("init-passphrase"),
    initPassphraseConfirm: document.getElementById("init-passphrase-confirm"),
    initError: document.getElementById("init-error"),
    btnInitSubmit: document.getElementById("btn-init-submit"),
    recoveryKeyValue: document.getElementById("recovery-key-value"),
    btnCopyRecovery: document.getElementById("btn-copy-recovery"),
    btnRecoveryConfirmed: document.getElementById("btn-recovery-confirmed"),

    formUnlock: document.getElementById("form-unlock"),
    unlockPassphrase: document.getElementById("unlock-passphrase"),
    unlockError: document.getElementById("unlock-error"),
    btnUnlockSubmit: document.getElementById("btn-unlock-submit"),
    unlockHomePath: document.getElementById("unlock-home-path"),

    navTabs: Array.from(document.querySelectorAll(".nav-tab")),
    navReviewBadge: document.getElementById("nav-review-badge"),
    btnAlerts: document.getElementById("btn-alerts"),
    alertsCount: document.getElementById("alerts-count"),
    alertsPanel: document.getElementById("alerts-panel"),
    alertsList: document.getElementById("alerts-list"),
    btnAlertsReadAll: document.getElementById("btn-alerts-read-all"),
    forecastToggle: Array.from(document.querySelectorAll("[data-forecast-days]")),
    forecastStatus: document.getElementById("forecast-status"),
    forecastBody: document.getElementById("forecast-body"),
    forecastSubtitle: document.getElementById("forecast-subtitle"),
    forecastMin: document.getElementById("forecast-min"),
    forecastBelow: document.getElementById("forecast-below"),
    forecastThreshold: document.getElementById("forecast-threshold"),
    forecastEvents: document.getElementById("forecast-events"),
    dataCheckPill: document.getElementById("data-check-pill"),
    trendsCard: document.getElementById("trends-card"),
    trendsBody: document.getElementById("trends-body"),
    investmentsCard: document.getElementById("investments-card"),
    investmentsTotal: document.getElementById("investments-total"),
    investmentsBody: document.getElementById("investments-body"),
    saveTrackStatus: document.getElementById("savetrack-status"),
    saveTrackRun: document.getElementById("savetrack-run"),
    saveTrackForm: document.getElementById("savetrack-form"),
    saveTrackPath: document.getElementById("savetrack-path"),
    dataCheckIssues: document.getElementById("data-check-issues"),
    holderReviewSection: document.getElementById("holder-review-section"),
    accountReviewSection: document.getElementById("account-review-section"),
    accountReviewStatus: document.getElementById("account-review-status"),
    accountReviewList: document.getElementById("account-review-list"),
    holderReviewStatus: document.getElementById("holder-review-status"),
    holderReviewList: document.getElementById("holder-review-list"),
    tabBudgets: document.getElementById("tab-budgets"),
    btnBudgetPrev: document.getElementById("btn-budget-prev"),
    btnBudgetNext: document.getElementById("btn-budget-next"),
    budgetMonthLabel: document.getElementById("budget-month-label"),
    budgetModeToggle: Array.from(document.querySelectorAll("[data-budget-mode]")),
    budgetRtaCard: document.getElementById("budget-rta-card"),
    budgetRta: document.getElementById("budget-rta"),
    budgetRtaSub: document.getElementById("budget-rta-sub"),
    budgetSummary: document.getElementById("budget-summary"),
    budgetStatus: document.getElementById("budget-status"),
    budgetList: document.getElementById("budget-list"),
    formBudgetAssign: document.getElementById("form-budget-assign"),
    budgetAddCategory: document.getElementById("budget-add-category"),
    budgetAddAmount: document.getElementById("budget-add-amount"),
    btnBudgetAdd: document.getElementById("btn-budget-add"),
    tabGoals: document.getElementById("tab-goals"),
    goalsShowArchived: document.getElementById("goals-show-archived"),
    btnGoalNew: document.getElementById("btn-goal-new"),
    goalFormCard: document.getElementById("goal-form-card"),
    goalFormTitle: document.getElementById("goal-form-title"),
    formGoal: document.getElementById("form-goal"),
    goalName: document.getElementById("goal-name"),
    goalKind: document.getElementById("goal-kind"),
    goalTarget: document.getElementById("goal-target"),
    goalDate: document.getElementById("goal-date"),
    goalMonthly: document.getElementById("goal-monthly"),
    goalAccount: document.getElementById("goal-account"),
    goalFormError: document.getElementById("goal-form-error"),
    btnGoalSave: document.getElementById("btn-goal-save"),
    btnGoalCancel: document.getElementById("btn-goal-cancel"),
    goalsStatus: document.getElementById("goals-status"),
    goalsList: document.getElementById("goals-list"),
    navInboxBadge: document.getElementById("nav-inbox-badge"),
    btnQuickScan: document.getElementById("btn-quick-scan"),
    btnPrivacyToggle: document.getElementById("btn-privacy-toggle"),
    btnLockVault: document.getElementById("btn-lock-vault"),
    securityBanner: document.getElementById("security-banner"),

    tabCockpit: document.getElementById("tab-cockpit"),
    tabReview: document.getElementById("tab-review"),
    tabTransactions: document.getElementById("tab-transactions"),
    tabAccounts: document.getElementById("tab-accounts"),
    tabAdvisor: document.getElementById("tab-advisor"),

    formTxFilter: document.getElementById("form-tx-filter"),
    txSearchQ: document.getElementById("tx-search-q"),
    txFilterAccount: document.getElementById("tx-filter-account"),
    txFilterCategory: document.getElementById("tx-filter-category"),
    txFilterPeriod: document.getElementById("tx-filter-period"),
    txFilterDirection: document.getElementById("tx-filter-direction"),
    btnTxFilter: document.getElementById("btn-tx-filter"),
    btnTxExport: document.getElementById("btn-tx-export"),
    txSummaryLine: document.getElementById("tx-summary-line"),
    txTableBody: document.getElementById("tx-table-body"),

    heroProvisionalBadge: document.getElementById("hero-provisional-badge"),
    cockpitPeriodSelect: document.getElementById("cockpit-period-select"),
    btnCockpitAutoClassify: document.getElementById("btn-cockpit-auto-classify"),
    heroAsOf: document.getElementById("hero-as-of"),
    heroSafeAmount: document.getElementById("hero-safe-amount"),
    heroLiquid: document.getElementById("hero-liquid"),
    heroBills: document.getElementById("hero-bills"),
    kpiIncome: document.getElementById("kpi-income"),
    kpiIncomeSub: document.getElementById("kpi-income-sub"),
    kpiSpend: document.getElementById("kpi-spend"),
    kpiSpendSub: document.getElementById("kpi-spend-sub"),
    kpiRecon: document.getElementById("kpi-recon"),
    kpiReconSub: document.getElementById("kpi-recon-sub"),
    kpiReconPill: document.getElementById("kpi-recon-pill"),
    catTotalCount: document.getElementById("cat-total-count"),
    categoryChart: document.getElementById("category-chart"),
    recentTxBody: document.getElementById("recent-tx-body"),
    btnGotoReview: document.getElementById("btn-goto-review"),

    reviewSubtitle: document.getElementById("review-subtitle"),
    btnAutoClassify: document.getElementById("btn-auto-classify"),
    reviewEmpty: document.getElementById("review-empty"),
    reviewList: document.getElementById("review-list"),
    btnReviewBackCockpit: document.getElementById("btn-review-back-cockpit"),
    btnReviewScan: document.getElementById("btn-review-scan"),

    inboxHomePath: document.getElementById("inbox-home-path"),
    inboxPendingCount: document.getElementById("inbox-pending-count"),
    inboxAttentionCount: document.getElementById("inbox-attention-count"),
    inputUploadStatement: document.getElementById("input-upload-statement"),
    labelUploadStatement: document.getElementById("label-upload-statement"),
    btnScanRetain: document.getElementById("btn-scan-retain"),
    btnScanAbsorb: document.getElementById("btn-scan-absorb"),
    btnCreateBackup: document.getElementById("btn-create-backup"),
    scanResultsBox: document.getElementById("scan-results-box"),
    scanSummaryPills: document.getElementById("scan-summary-pills"),
    scanOutcomesList: document.getElementById("scan-outcomes-list"),

    formAddAccount: document.getElementById("form-add-account"),
    accLabel: document.getElementById("acc-label"),
    accInstitution: document.getElementById("acc-institution"),
    accType: document.getElementById("acc-type"),
    accLast4: document.getElementById("acc-last4"),
    accError: document.getElementById("acc-error"),
    btnAddAccount: document.getElementById("btn-add-account"),
    accountsCount: document.getElementById("accounts-count"),
    accountsTableBody: document.getElementById("accounts-table-body"),
    statementsPanel: document.getElementById("statements-panel"),
    statementsCount: document.getElementById("statements-count"),
    statementsTableBody: document.getElementById("statements-table-body"),

    advisorAsOf: document.getElementById("advisor-as-of"),
    advisorHealthPill: document.getElementById("advisor-health-pill"),
    advisorHealthScore: document.getElementById("advisor-health-score"),
    advisorRunway: document.getElementById("advisor-runway"),
    advisorLiquid: document.getElementById("advisor-liquid"),
    advisorFees: document.getElementById("advisor-fees"),
    advisorIncomeSub: document.getElementById("advisor-income-sub"),
    advisorAllocation: document.getElementById("advisor-allocation"),
    advisorNwAsOf: document.getElementById("advisor-nw-as-of"),
    advisorNwAssets: document.getElementById("advisor-nw-assets"),
    advisorNwLiabilities: document.getElementById("advisor-nw-liabilities"),
    advisorNwTotal: document.getElementById("advisor-nw-total"),
    advisorManualCount: document.getElementById("advisor-manual-count"),
    formManualBalance: document.getElementById("form-manual-balance"),
    manualLabel: document.getElementById("manual-label"),
    manualClass: document.getElementById("manual-class"),
    manualType: document.getElementById("manual-type"),
    manualBalance: document.getElementById("manual-balance"),
    manualApr: document.getElementById("manual-apr"),
    manualMinPayment: document.getElementById("manual-min-payment"),
    btnManualAdd: document.getElementById("btn-manual-add"),
    advisorManualList: document.getElementById("advisor-manual-list"),
    advisorPayrollBadge: document.getElementById("advisor-payroll-badge"),
    advisorPayrollSummary: document.getElementById("advisor-payroll-summary"),
    advisorTrueSavingsRate: document.getElementById("advisor-true-savings-rate"),
    advisorPretaxSavings: document.getElementById("advisor-pretax-savings"),
    formPayrollProfile: document.getElementById("form-payroll-profile"),
    payrollGross: document.getElementById("payroll-gross"),
    payrollCadence: document.getElementById("payroll-cadence"),
    payroll401k: document.getElementById("payroll-401k"),
    payrollHsa: document.getElementById("payroll-hsa"),
    btnPayrollSave: document.getElementById("btn-payroll-save"),
    formDebtPlan: document.getElementById("form-debt-plan"),
    debtExtraPayment: document.getElementById("debt-extra-payment"),
    btnDebtCompare: document.getElementById("btn-debt-compare"),
    advisorDebtEmpty: document.getElementById("advisor-debt-empty"),
    advisorDebtResult: document.getElementById("advisor-debt-result"),
    debtAvalancheMonths: document.getElementById("debt-avalanche-months"),
    debtAvalancheInterest: document.getElementById("debt-avalanche-interest"),
    debtSnowballMonths: document.getElementById("debt-snowball-months"),
    debtSnowballInterest: document.getElementById("debt-snowball-interest"),
    debtInterestSaved: document.getElementById("debt-interest-saved"),
    advisorOllamaBadge: document.getElementById("advisor-ollama-badge"),
    btnOpenChatAdvisor: document.getElementById("btn-open-chat-advisor"),
    chatFab: document.getElementById("chat-fab"),
    chatFabDot: document.getElementById("chat-fab-dot"),
    chatDrawer: document.getElementById("chat-drawer"),
    chatHeaderDot: document.getElementById("chat-header-dot"),
    chatStatusText: document.getElementById("chat-status-text"),
    chatModelSelect: document.getElementById("chat-model-select"),
    btnChatClear: document.getElementById("btn-chat-clear"),
    btnChatClose: document.getElementById("btn-chat-close"),
    chatMessages: document.getElementById("chat-messages"),
    chatWelcome: document.getElementById("chat-welcome"),
    chatForm: document.getElementById("chat-form"),
    chatInput: document.getElementById("chat-input"),
    btnChatSend: document.getElementById("btn-chat-send"),
    advisorSubsMonthly: document.getElementById("advisor-subs-monthly"),
    advisorSubsAnnual: document.getElementById("advisor-subs-annual"),
    advisorSubsHikes: document.getElementById("advisor-subs-hikes"),
    advisorSubsList: document.getElementById("advisor-subs-list"),
    formBudgetUpsert: document.getElementById("form-budget-upsert"),
    budgetCategorySelect: document.getElementById("budget-category-select"),
    budgetLimitDollars: document.getElementById("budget-limit-dollars"),
    btnBudgetSave: document.getElementById("btn-budget-save"),
    advisorBudgetsList: document.getElementById("advisor-budgets-list"),
    advisorRecsCount: document.getElementById("advisor-recs-count"),
    advisorRecsList: document.getElementById("advisor-recommendations-list"),
    advisorTopicsList: document.getElementById("advisor-topics-list"),
    formAdvisorPreview: document.getElementById("form-advisor-preview"),
    advisorQuestion: document.getElementById("advisor-question"),
    advisorBlocklist: document.getElementById("advisor-blocklist"),
    advisorCoarsenMode: document.getElementById("advisor-coarsen-mode"),
    btnAdvisorPreview: document.getElementById("btn-advisor-preview"),
    btnAdvisorApprove: document.getElementById("btn-advisor-approve"),
    advisorPreviewResult: document.getElementById("advisor-preview-result"),
    advisorLeakBadge: document.getElementById("advisor-leak-badge"),
    advisorPayloadSha: document.getElementById("advisor-payload-sha"),
    advisorViolationsList: document.getElementById("advisor-violations-list"),
    advisorPayloadJson: document.getElementById("advisor-payload-json"),

    toastContainer: document.getElementById("toast-container"),
  };

  /* --------------------------------------------------------------------------
   * Formatting & Utilities
   * ------------------------------------------------------------------------ */

  const currencyFormatter = new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });

  function formatCents(cents, options = {}) {
    const num = Number(cents);
    if (!Number.isFinite(num)) return "\u2014";
    const dollars = num / 100;
    const formatted = currencyFormatter.format(Math.abs(dollars));
    if (num < 0) return `-${formatted}`;
    if (options.showPlus && num > 0) return `+${formatted}`;
    return formatted;
  }

  function formatTimestamp(isoString) {
    if (!isoString) return "No statements imported yet";
    const dateOnlyMatch = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(isoString).trim());
    if (dateOnlyMatch) {
      const year = Number(dateOnlyMatch[1]);
      const month = Number(dateOnlyMatch[2]);
      const day = Number(dateOnlyMatch[3]);
      const localDate = new Date(year, month - 1, day);
      if (!Number.isNaN(localDate.getTime())) {
        return `As of ${localDate.toLocaleDateString("en-US", {
          month: "short",
          day: "numeric",
          year: "numeric",
        })}`;
      }
    }
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return `As of ${isoString}`;
    return `As of ${parsed.toLocaleString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit",
    })}`;
  }

  function formatPeriodLabel(period) {
    if (period === "30d") return "Last 30 Days";
    if (period === "all") return "All Imported";
    const match = /^(\d{4})-(\d{2})$/.exec(String(period || ""));
    if (match) {
      const localDate = new Date(Number(match[1]), Number(match[2]) - 1, 1);
      if (!Number.isNaN(localDate.getTime())) {
        return localDate.toLocaleDateString("en-US", {
          month: "short",
          year: "numeric",
        });
      }
    }
    return String(period || "Last 30 Days");
  }

  function formatCategoryLabel(categoryId) {
    if (!categoryId) return "Uncategorized";
    const known = state.categoryMap.get(categoryId);
    if (known && known.name) return known.name;
    return String(categoryId)
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  }

  function formatAccountType(typeStr) {
    if (!typeStr) return "\u2014";
    return String(typeStr)
      .replace(/[_-]+/g, " ")
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  }

  function createEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function showAlert(el, message) {
    if (!message) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.textContent = message;
    el.hidden = false;
  }

  function showToast(message, variant = "default") {
    const toast = createEl(
      "div",
      variant === "default" ? "toast" : `toast toast-${variant}`,
      message
    );
    els.toastContainer.appendChild(toast);
    window.setTimeout(() => {
      toast.remove();
    }, 4200);
  }

  async function apiFetch(path, options = {}) {
    const config = {
      method: options.method || "GET",
      headers: { Accept: "application/json" },
    };
    if (options.body !== undefined) {
      config.headers["Content-Type"] = "application/json";
      config.body = JSON.stringify(options.body);
    }

    const res = await fetch(path.replace(/^\/api\//, "/api/v1/"), config);
    let data = null;
    try {
      data = await res.json();
    } catch (_err) {
      data = null;
    }

    if (!res.ok) {
      // FastAPI validation errors (422) carry a list of {msg} objects, not a string.
      const firstIssue =
        data && Array.isArray(data.detail) && data.detail[0] && data.detail[0].msg;
      const detail =
        (data && typeof data.detail === "string" && data.detail) ||
        firstIssue ||
        `Request failed (${res.status})`;
      const error = new Error(detail);
      error.status = res.status;
      error.data = data;
      throw error;
    }
    return data;
  }

  /* --------------------------------------------------------------------------
   * Screen & Privacy State
   * ------------------------------------------------------------------------ */

  function setActiveScreen(screenName) {
    els.screenLoading.hidden = screenName !== "loading";
    els.screenInit.hidden = screenName !== "init";
    els.screenUnlock.hidden = screenName !== "unlock";
    els.screenMain.hidden = screenName !== "main";

    const isUnlocked = screenName === "main";
    if (els.chatFab) {
      els.chatFab.hidden = !isUnlocked || state.chatOpen;
    }
    if (!isUnlocked && state.chatOpen) {
      closeChatDrawer();
    }

    if (screenName === "init" && !els.initFormPanel.hidden) {
      els.initPassphrase.focus();
    } else if (screenName === "unlock") {
      els.unlockPassphrase.focus();
    }
  }

  function setPrivacyBlur(enabled) {
    state.privacyBlur = Boolean(enabled);
    document.body.classList.toggle("privacy-blur", state.privacyBlur);
    els.btnPrivacyToggle.setAttribute("aria-pressed", String(state.privacyBlur));
    try {
      window.sessionStorage.setItem("paydar_privacy_blur", state.privacyBlur ? "1" : "0");
    } catch (_err) {
      // Ignore storage errors in restricted contexts
    }
  }

  function setActiveTab(tabName) {
    state.activeTab = tabName;
    els.tabCockpit.hidden = tabName !== "cockpit";
    els.tabReview.hidden = tabName !== "review";
    if (els.tabTransactions) els.tabTransactions.hidden = tabName !== "transactions";
    els.tabAccounts.hidden = tabName !== "accounts";
    els.tabAdvisor.hidden = tabName !== "advisor";
    els.tabBudgets.hidden = tabName !== "budgets";
    els.tabGoals.hidden = tabName !== "goals";

    for (const btn of els.navTabs) {
      const active = btn.dataset.tab === tabName;
      btn.classList.toggle("is-active", active);
      if (active) {
        btn.setAttribute("aria-current", "page");
      } else {
        btn.removeAttribute("aria-current");
      }
    }

    if (tabName === "review") {
      renderReviewQueue();
    } else if (tabName === "transactions") {
      loadTransactions();
    } else if (tabName === "advisor") {
      renderAdvisor();
    } else if (tabName === "budgets") {
      if (!state.budget.month) state.budget.month = latestDataMonthKey();
      loadBudgets();
    } else if (tabName === "goals") {
      loadGoals();
    }
  }

  /* --------------------------------------------------------------------------
   * Data Loading
   * ------------------------------------------------------------------------ */

  async function refreshStatus() {
    const status = await apiFetch("/api/status");
    state.status = status;
    renderStatusMeta();
    return status;
  }

  async function loadUnlockedData() {
    const periodParam = encodeURIComponent(state.activePeriod || "30d");
    const [
      status,
      dashboard,
      review,
      transactions,
      advisorHealth,
      advisorOllamaStatus,
      advisorNetWorth,
      advisorManualBalances,
      advisorPayroll,
      advisorSubscriptions,
      advisorBudgets,
      dataCheck,
    ] = await Promise.all([
      apiFetch("/api/status"),
      apiFetch(`/api/dashboard?period=${periodParam}`),
      apiFetch("/api/review"),
      apiFetch(buildTransactionsQueryUrl()).catch(() => null),
      apiFetch("/api/advisor/health").catch(() => null),
      apiFetch("/api/advisor/ollama-status").catch(() => null),
      apiFetch("/api/advisor/net-worth").catch(() => null),
      apiFetch("/api/advisor/manual-balances").catch(() => null),
      apiFetch("/api/advisor/payroll").catch(() => null),
      apiFetch("/api/advisor/subscriptions").catch(() => null),
      apiFetch(`/api/budgets?period=${periodParam}`).catch(() => null),
      apiFetch("/api/data-check").catch(() => null),
    ]);

    state.status = status;
    state.dashboard = dashboard;
    if (dashboard && dashboard.active_period) {
      state.activePeriod = dashboard.active_period;
    }
    state.review = review;
    state.transactions = transactions;
    state.advisorHealth = advisorHealth;
    state.advisorOllamaStatus = advisorOllamaStatus;
    state.advisorNetWorth = advisorNetWorth;
    state.advisorManualBalances = advisorManualBalances;
    state.advisorPayroll = advisorPayroll;
    state.advisorSubscriptions = advisorSubscriptions;
    state.advisorBudgets = advisorBudgets;
    state.dataCheck = dataCheck;
    state.categoryMap = new Map();
    if (review && Array.isArray(review.categories)) {
      for (const cat of review.categories) {
        state.categoryMap.set(cat.category_id, cat);
      }
    }

    renderStatusMeta();
    renderSecurityBanner();
    renderCockpit();
    renderReviewQueue();
    populateTransactionFilters();
    renderTransactions();
    renderAccountsAndStatements();
    renderAdvisor();
    await loadWave18Extras();
  }

  async function loadDashboardForPeriod(period) {
    const nextPeriod = period || "30d";
    state.activePeriod = nextPeriod;
    try {
      const dashboard = await apiFetch(`/api/dashboard?period=${encodeURIComponent(nextPeriod)}`);
      state.dashboard = dashboard;
      if (dashboard && dashboard.active_period) {
        state.activePeriod = dashboard.active_period;
      }
      renderCockpit();
      renderAccountsAndStatements();
    } catch (err) {
      showToast(err.message || "Failed to reload period.", "rose");
    }
  }

  async function handleAutoClassify() {
    if (state.reapplying) return;
    state.reapplying = true;
    const buttons = [els.btnAutoClassify, els.btnCockpitAutoClassify].filter(Boolean);
    for (const btn of buttons) {
      btn.disabled = true;
      btn.textContent = "Classifying\u2026";
    }
    try {
      const result = await apiFetch("/api/rules/reapply", { method: "POST" });
      const updated = Number(result && result.updated ? result.updated : 0);
      showToast(
        `Auto-classified ${updated} transaction${updated === 1 ? "" : "s"}`,
        updated > 0 ? "emerald" : "default"
      );
      await loadUnlockedData();
    } catch (err) {
      showToast(err.message || "Auto-classify failed.", "rose");
    } finally {
      state.reapplying = false;
      for (const btn of buttons) {
        btn.disabled = false;
        btn.textContent = "Auto-Classify";
      }
    }
  }

  function renderStatusMeta() {
    const status = state.status;
    if (!status) return;

    const home = status.paydar_home || "\u2014";
    els.unlockHomePath.textContent = home;
    els.inboxHomePath.textContent = home;
    els.inboxPendingCount.textContent = String(status.inbox_count ?? 0);
    els.inboxAttentionCount.textContent = String(status.needs_attention_count ?? 0);

    const inboxCount = Number(status.inbox_count || 0);
    if (inboxCount > 0) {
      els.navInboxBadge.textContent = String(inboxCount);
      els.navInboxBadge.hidden = false;
    } else {
      els.navInboxBadge.hidden = true;
    }
  }

  function renderSecurityBanner() {
    const meta = state.unlockMeta;
    if (!meta) {
      els.securityBanner.hidden = true;
      return;
    }
    const messages = [];
    if (meta.chain_ok === false) {
      messages.push("Audit chain integrity check reported an anomaly. Inspect vault logs before trusting totals.");
    }
    if (Number(meta.failures_before) > 0) {
      const n = Number(meta.failures_before);
      messages.push(`${n} failed unlock attempt${n === 1 ? "" : "s"} recorded before this session.`);
    }

    if (messages.length > 0) {
      els.securityBanner.textContent = messages.join(" ");
      els.securityBanner.className =
        meta.chain_ok === false
          ? "alert alert-rose banner-spacer"
          : "alert alert-amber banner-spacer";
      els.securityBanner.hidden = false;
    } else {
      els.securityBanner.hidden = true;
    }
  }

  /* --------------------------------------------------------------------------
   * Render: Cockpit Tab
   * ------------------------------------------------------------------------ */

  function dataCheckIssues(dc) {
    const out = [];
    for (const t of dc.twins || []) {
      out.push(`${t.a} and ${t.b} look like one account (${t.shared_rows} transactions in common). Run paydar reimport.`);
    }
    for (const a of dc.accounts || []) {
      if (a.copies_left > 0) out.push(`${a.label}: ${a.copies_left} transactions stored twice. Run paydar reimport.`);
      if (a.mismatched > 0) out.push(`${a.label}: ${a.mismatched} statement(s) whose math does not add up.`);
      for (const b of a.chain_breaks || []) {
        out.push(`${a.label}: balance jumps ${formatCents(b.delta_cents)} between ${b.prev_end} and ${b.next_start}.`);
      }
      for (const g of a.gaps || []) out.push(`${a.label}: no statement from ${g.from} to ${g.to}.`);
      if (!a.last_day) {
        out.push(`${a.label}: no statements imported yet.`);
        continue;
      }
      if (a.balance_cents === null) out.push(`${a.label}: no balance on any statement.`);
      if (a.balance_behind) out.push(`${a.label}: balance is from ${a.balance_as_of}; newer files carry no balance.`);
      if (a.stale) out.push(`${a.label}: last statement ends ${a.last_day}, behind your other accounts.`);
      if (a.credit_balance) out.push(`${a.label}: shows a credit balance; confirm with the issuer.`);
    }
    return out;
  }

  // Month by month: newest first; a month with missing statements says so in "Covered".
  function renderTrends(data) {
    const worth = new Map(((data && data.net_worth) || []).map((p) => [p.month, p]));
    const flow = new Map(((data && data.cash_flow) || []).map((p) => [p.month, p]));
    const months = [...new Set([...worth.keys(), ...flow.keys()])].sort().reverse();
    els.trendsCard.hidden = months.length === 0;
    clearNode(els.trendsBody);
    for (const month of months) {
      const w = worth.get(month);
      const f = flow.get(month);
      const tr = createEl("tr");
      tr.appendChild(createEl("td", "", formatMonthLong(month)));
      tr.appendChild(createEl("td", "col-right money", w ? formatCents(w.net_worth_cents) : ""));
      const partial = w && w.accounts_covered < w.accounts_open;
      tr.appendChild(createEl("td", partial ? "col-right text-muted" : "col-right", w ? `${w.accounts_covered}/${w.accounts_open}` : ""));
      tr.appendChild(createEl("td", "col-right money", f ? formatCents(f.income_cents) : ""));
      tr.appendChild(createEl("td", "col-right money", f ? formatCents(f.spending_cents) : ""));
      tr.appendChild(createEl("td", "col-right money", f ? formatCents(f.net_cents) : ""));
      els.trendsBody.appendChild(tr);
    }
  }

  async function loadTrends() {
    renderTrends(await apiFetch("/api/trends?months=12").catch(() => null));
  }

  // Investments: one table per account, positions largest first, from the newest statement.
  function renderInvestments(data) {
    const accounts = (data && data.accounts) || [];
    els.investmentsCard.hidden = accounts.length === 0;
    clearNode(els.investmentsBody);
    if (!accounts.length) return;
    els.investmentsTotal.textContent = formatCents(data.total_cents);
    for (const acct of accounts) {
      const head = createEl("p", "mono-subtle");
      const check = acct.recon_status === "reconciled" ? "math checks out" : "math not confirmed";
      head.textContent = `${acct.label} · ${formatCents(acct.value_cents)} · as of ${formatShortDate(acct.as_of, true)} · ${check}`;
      els.investmentsBody.appendChild(head);
      const wrap = createEl("div", "table-wrap");
      const table = createEl("table", "data-table");
      const thead = createEl("thead");
      const hr = createEl("tr");
      for (const [label, right] of [["Holding", false], ["Quantity", true], ["Price", true], ["Value", true], ["Share", true]]) {
        hr.appendChild(createEl("th", right ? "col-right" : "", label));
      }
      thead.appendChild(hr);
      table.appendChild(thead);
      const tbody = createEl("tbody");
      for (const h of acct.holdings) {
        const tr = createEl("tr");
        const name = h.symbol ? `${h.symbol} · ${h.description}` : h.description;
        const share = acct.value_cents ? `${((h.market_value_cents / acct.value_cents) * 100).toFixed(1)}%` : "";
        tr.appendChild(createEl("td", "", name));
        tr.appendChild(createEl("td", "col-right money", h.security_type === "cash" ? "" : h.quantity));
        tr.appendChild(createEl("td", "col-right money", h.unit_price ? `$${h.unit_price}` : ""));
        tr.appendChild(createEl("td", "col-right money", formatCents(h.market_value_cents)));
        tr.appendChild(createEl("td", "col-right money", share));
        tbody.appendChild(tr);
      }
      table.appendChild(tbody);
      wrap.appendChild(table);
      els.investmentsBody.appendChild(wrap);
    }
  }

  async function loadInvestments() {
    renderInvestments(await apiFetch("/api/investments").catch(() => null));
  }

  // SaveTrack: pick the template once, then one click writes a dated, filled copy next to it.
  function renderSaveTrack(info) {
    const name = info && info.template_name;
    els.saveTrackRun.hidden = !name;
    els.saveTrackForm.hidden = Boolean(name);
    els.saveTrackStatus.textContent = name
      ? `Template: ${name}. Each update saves a new dated copy next to it.`
      : "Month-end balances into a dated copy of your SaveTrack template. Choose the template once.";
  }

  async function loadSaveTrack() {
    renderSaveTrack(await apiFetch("/api/savetrack").catch(() => null));
  }

  async function runSaveTrack() {
    els.saveTrackRun.disabled = true;
    try {
      const out = await apiFetch("/api/savetrack", { method: "POST" });
      const warn = out.values_from_failed_math
        ? ` ${out.values_from_failed_math} value(s) come from statements whose math failed.`
        : "";
      showToast(`Saved ${out.filename} (${out.months_filled} month(s)).${warn}`, warn ? "amber" : "emerald");
    } catch (err) {
      showToast(err.message, "rose");
    } finally {
      els.saveTrackRun.disabled = false;
    }
  }

  async function setSaveTrackTemplate(event) {
    event.preventDefault();
    try {
      const info = await apiFetch("/api/savetrack", {
        method: "PUT",
        body: { template_path: els.saveTrackPath.value.trim() },
      });
      renderSaveTrack(info);
      showToast(`SaveTrack template set: ${info.template_name}`, "emerald");
    } catch (err) {
      showToast(err.message, "rose");
    }
  }

  els.saveTrackRun.addEventListener("click", runSaveTrack);
  els.saveTrackForm.addEventListener("submit", setSaveTrackTemplate);

  function renderDataCheck() {
    const dc = state.dataCheck;
    clearNode(els.dataCheckIssues);
    if (!dc) {
      els.dataCheckPill.textContent = "Unavailable";
      els.dataCheckPill.className = "pill pill-muted";
      return;
    }
    const tone = { green: "pill-emerald", amber: "pill-amber", red: "pill-rose" }[dc.status] || "pill-muted";
    const word = { green: "All checks pass", amber: "Needs a look", red: "Numbers off" }[dc.status] || "Unknown";
    els.dataCheckPill.textContent = word;
    els.dataCheckPill.className = `pill ${tone}`;
    const issues = dataCheckIssues(dc);
    if (issues.length === 0) {
      const n = (dc.counts && dc.counts.accounts) || 0;
      els.dataCheckIssues.appendChild(
        createEl("li", "forecast-event-empty", `Every check passed across ${n} account${n === 1 ? "" : "s"}.`)
      );
      return;
    }
    for (const text of issues.slice(0, 12)) {
      els.dataCheckIssues.appendChild(createEl("li", "data-check-issue", text));
    }
    if (issues.length > 12) {
      els.dataCheckIssues.appendChild(
        createEl("li", "forecast-event-empty", `${issues.length - 12} more: run paydar data-check for the full report.`)
      );
    }
  }

  function renderCockpit() {
    const d = state.dashboard;
    if (!d) return;
    renderDataCheck();
    loadSaveTrack();
    loadInvestments();
    loadTrends();

    // Hero Safe-to-Spend
    els.heroSafeAmount.textContent = formatCents(d.safe_to_spend_cents);
    els.heroSafeAmount.classList.toggle("text-rose", Number(d.safe_to_spend_cents) < 0);
    els.heroLiquid.textContent = formatCents(d.liquid_balance_cents);
    els.heroBills.textContent = formatCents(d.upcoming_bills_cents);
    els.heroProvisionalBadge.hidden = !d.provisional;
    els.heroAsOf.textContent = formatTimestamp(d.as_of);

    // Summary Strip (labels match active period so 2+ months never reads as "Monthly")
    const activePeriod = d.active_period || state.activePeriod || "30d";
    const periodLabel = formatPeriodLabel(activePeriod);
    const kpiIncomeLabel = document.getElementById("kpi-income-label");
    const kpiSpendLabel = document.getElementById("kpi-spend-label");
    if (kpiIncomeLabel) kpiIncomeLabel.textContent = `${periodLabel} Income`;
    if (kpiSpendLabel) kpiSpendLabel.textContent = `${periodLabel} Net Spend`;
    els.kpiIncome.textContent = formatCents(d.income_cents);
    els.kpiSpend.textContent = formatCents(d.net_spend_cents);

    const cb = d.cashflow_breakdown || {};
    if (els.kpiIncomeSub) {
      els.kpiIncomeSub.textContent = `Salary ${formatCents(cb.salary_cents ?? 0)} \u00b7 Other ${formatCents(cb.other_income_cents ?? 0)}`;
    }
    if (els.kpiSpendSub) {
      const netCf = formatCents(cb.net_cash_flow_cents ?? 0, { showPlus: true });
      els.kpiSpendSub.textContent = `Expenses ${formatCents(cb.expenses_cents ?? 0)} \u00b7 P2P ${formatCents(cb.p2p_net_cents ?? 0)} \u00b7 Net ${netCf}`;
    }

    const statements = Array.isArray(d.statements) ? d.statements : [];
    const reconciledCount = statements.filter((s) => s.recon_status === "reconciled").length;
    const mismatchCount = statements.filter((s) => s.recon_status === "mismatch").length;

    els.kpiRecon.textContent = `${reconciledCount} / ${statements.length}`;
    if (els.kpiReconSub) {
      const filesCount = Number(d.files_count ?? 0);
      const fileLabel = filesCount === 1 ? "1 uploaded file" : `${filesCount} uploaded files`;
      els.kpiReconSub.textContent = `${fileLabel} \u00b7 ${formatCents(cb.transfers_excluded_cents ?? 0)} transfers excluded`;
    }
    if (statements.length === 0) {
      els.kpiReconPill.className = "pill pill-muted";
      els.kpiReconPill.textContent = "None";
    } else if (mismatchCount > 0) {
      els.kpiReconPill.className = "pill pill-rose";
      els.kpiReconPill.textContent = `${mismatchCount} Mismatch`;
    } else if (reconciledCount === statements.length) {
      els.kpiReconPill.className = "pill pill-emerald";
      els.kpiReconPill.textContent = "All Clear";
    } else {
      els.kpiReconPill.className = "pill pill-amber";
      els.kpiReconPill.textContent = "Pending";
    }

    // Period selector
    if (els.cockpitPeriodSelect) {
      const periods =
        Array.isArray(d.available_periods) && d.available_periods.length > 0
          ? d.available_periods
          : ["30d", "all"];
      const activePeriod = d.active_period || state.activePeriod || "30d";
      clearNode(els.cockpitPeriodSelect);
      for (const period of periods) {
        const option = document.createElement("option");
        option.value = period;
        option.textContent = formatPeriodLabel(period);
        if (period === activePeriod) option.selected = true;
        els.cockpitPeriodSelect.appendChild(option);
      }
      els.cockpitPeriodSelect.value = activePeriod;
    }

    // Review badge
    const reviewCount = Number(
      state.review && Array.isArray(state.review.items)
        ? state.review.items.length
        : d.review_count || 0
    );
    if (reviewCount > 0) {
      els.navReviewBadge.textContent = String(reviewCount);
      els.navReviewBadge.hidden = false;
      els.btnGotoReview.textContent = `Review ${reviewCount} flagged`;
      els.btnGotoReview.hidden = false;
      if (els.btnCockpitAutoClassify) els.btnCockpitAutoClassify.hidden = false;
    } else {
      els.navReviewBadge.hidden = true;
      els.btnGotoReview.hidden = true;
      if (els.btnCockpitAutoClassify) els.btnCockpitAutoClassify.hidden = true;
    }

    renderCategoryChart(Array.isArray(d.by_category) ? d.by_category : []);
    renderRecentTransactions(Array.isArray(d.recent_transactions) ? d.recent_transactions : []);
  }

  function renderCategoryChart(categories) {
    clearNode(els.categoryChart);

    const sorted = categories
      .filter((c) => Number(c.net_spend_cents) > 0)
      .sort((a, b) => Number(b.net_spend_cents) - Number(a.net_spend_cents));

    els.catTotalCount.textContent = `${sorted.length} ${sorted.length === 1 ? "category" : "categories"}`;

    if (sorted.length === 0) {
      const empty = createEl("p", "muted-copy", "No categorized spend recorded yet.");
      els.categoryChart.appendChild(empty);
      return;
    }

    const maxSpend = Math.max(...sorted.map((c) => Number(c.net_spend_cents)), 1);

    for (const item of sorted) {
      const row = createEl("div", "cat-row");
      const top = createEl("div", "cat-row-top");

      const nameWrap = createEl("div", "cat-name-wrap");
      nameWrap.appendChild(createEl("span", "cat-name", formatCategoryLabel(item.category_id)));
      if (item.group_key) {
        nameWrap.appendChild(createEl("span", "cat-group", item.group_key));
      }

      const amount = createEl("span", "cat-amount money", formatCents(item.net_spend_cents));
      top.appendChild(nameWrap);
      top.appendChild(amount);

      const bar = document.createElement("progress");
      bar.className = "cat-progress";
      bar.max = maxSpend;
      bar.value = Number(item.net_spend_cents);
      bar.setAttribute("aria-label", `${formatCategoryLabel(item.category_id)} spend`);

      row.appendChild(top);
      row.appendChild(bar);
      els.categoryChart.appendChild(row);
    }
  }

  function renderRecentTransactions(transactions) {
    clearNode(els.recentTxBody);

    if (transactions.length === 0) {
      const tr = document.createElement("tr");
      const td = createEl("td", "table-empty-cell", "No transactions yet. Drop statements into Inbox/ and scan.");
      td.colSpan = 4;
      tr.appendChild(td);
      els.recentTxBody.appendChild(tr);
      return;
    }

    for (const tx of transactions) {
      const tr = document.createElement("tr");

      // Date
      tr.appendChild(createEl("td", "mono-subtle", tx.tx_date || "\u2014"));

      // Merchant
      const merchantTd = document.createElement("td");
      const primaryName = tx.normalized_merchant || tx.raw_description || "Unknown Merchant";
      const merchantLine = createEl("div", "tx-merchant", primaryName);
      if (tx.needs_review) {
        const dot = createEl("span", "tx-flag-dot");
        dot.title = "Needs review";
        merchantLine.appendChild(dot);
      }
      merchantTd.appendChild(merchantLine);
      if (tx.raw_description && tx.normalized_merchant && tx.raw_description !== tx.normalized_merchant) {
        merchantTd.appendChild(createEl("div", "tx-raw", tx.raw_description));
      }
      tr.appendChild(merchantTd);

      // Category
      const catTd = document.createElement("td");
      const catClass = tx.needs_review ? "pill pill-amber" : "pill";
      catTd.appendChild(createEl("span", catClass, formatCategoryLabel(tx.category_id)));
      tr.appendChild(catTd);

      // Amount (strict user perspective: + = earned/saved, - = expense, transfer = neutral)
      const userAmt =
        typeof tx.user_amount_cents === "number" ? tx.user_amount_cents : tx.amount_cents;
      const isTransfer =
        tx.direction === "transfer" || tx.category_id === "internal_transfer";
      let amtClass = "col-right money";
      let amtText;
      if (isTransfer) {
        amtClass = "col-right money mono-subtle";
        amtText = `\u2194 ${formatCents(Math.abs(userAmt))}`;
      } else if (userAmt > 0) {
        amtClass = "col-right money text-emerald";
        amtText = formatCents(userAmt, { showPlus: true });
      } else {
        amtClass = "col-right money text-rose";
        amtText = formatCents(userAmt);
      }
      tr.appendChild(createEl("td", amtClass, amtText));

      els.recentTxBody.appendChild(tr);
    }
  }

  /* --------------------------------------------------------------------------
   * Render: Review Queue Tab
   * ------------------------------------------------------------------------ */

  function buildCategorySelect(categories, currentCategoryId) {
    const select = createEl("select", "review-select");
    select.setAttribute("aria-label", "Select category");

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose category\u2026";
    select.appendChild(placeholder);

    const groups = new Map();
    for (const cat of categories) {
      const groupKey = cat.group_key || "other";
      if (!groups.has(groupKey)) groups.set(groupKey, []);
      groups.get(groupKey).push(cat);
    }

    for (const [groupKey, list] of groups.entries()) {
      const optgroup = document.createElement("optgroup");
      optgroup.label = formatAccountType(groupKey);
      for (const cat of list) {
        const option = document.createElement("option");
        option.value = cat.category_id;
        option.textContent = cat.name || formatCategoryLabel(cat.category_id);
        if (currentCategoryId && cat.category_id === currentCategoryId) {
          option.selected = true;
        }
        optgroup.appendChild(option);
      }
      select.appendChild(optgroup);
    }

    return select;
  }

  function renderReviewQueue() {
    clearNode(els.reviewList);
    const items = (state.review && Array.isArray(state.review.items)) ? state.review.items : [];
    const categories = (state.review && Array.isArray(state.review.categories)) ? state.review.categories : [];

    if (items.length === 0) {
      updateInboxZero();
      els.reviewSubtitle.textContent = "All transactions are categorized.";
      state.selectedReviewIndex = 0;
      renderHolderReview();
      return;
    }

    els.reviewEmpty.hidden = true;
    els.reviewSubtitle.textContent = `${items.length} transaction${items.length === 1 ? "" : "s"} awaiting categorization.`;
    if (state.selectedReviewIndex >= items.length) {
      state.selectedReviewIndex = items.length - 1;
    }

    items.forEach((item, index) => {
      const card = createEl(
        "article",
        index === state.selectedReviewIndex ? "review-card is-selected" : "review-card"
      );
      card.dataset.index = String(index);
      card.dataset.txId = item.tx_id;

      // Left column: metadata & merchant
      const left = document.createElement("div");
      const metaRow = createEl("div", "review-meta-row");
      metaRow.appendChild(createEl("span", "mono-subtle", item.tx_date || "\u2014"));
      if (item.post_date && item.post_date !== item.tx_date) {
        metaRow.appendChild(createEl("span", "mono-subtle", `Posted ${item.post_date}`));
      }
      if (item.account_label) {
        metaRow.appendChild(createEl("span", "pill", item.account_label));
      }
      if (item.review_reason) {
        metaRow.appendChild(createEl("span", "pill pill-amber", item.review_reason));
      }
      left.appendChild(metaRow);

      const merchantName = item.normalized_merchant || item.raw_description || "Unknown Merchant";
      left.appendChild(createEl("div", "review-merchant", merchantName));
      if (item.raw_description) {
        left.appendChild(createEl("div", "review-raw", item.raw_description));
      }

      // Right column: amount & controls (user perspective +/-)
      const right = createEl("div", "review-right");
      const itemUserAmt =
        typeof item.user_amount_cents === "number" ? item.user_amount_cents : item.amount_cents;
      const itemIsTransfer =
        item.direction === "transfer" || item.category_id === "internal_transfer";
      const itemAmtClass = itemIsTransfer
        ? "review-amount money mono-subtle"
        : itemUserAmt > 0
          ? "review-amount money text-emerald"
          : "review-amount money text-rose";
      const itemAmtText = itemIsTransfer
        ? `\u2194 ${formatCents(Math.abs(itemUserAmt))}`
        : formatCents(itemUserAmt, { showPlus: itemUserAmt > 0 });
      right.appendChild(createEl("div", itemAmtClass, itemAmtText));

      const controls = createEl("div", "review-controls");
      const select = buildCategorySelect(categories, item.category_id);

      const ruleLabel = createEl("label", "checkbox-label");
      const ruleCheckbox = document.createElement("input");
      ruleCheckbox.type = "checkbox";
      ruleCheckbox.checked = true;
      ruleLabel.appendChild(ruleCheckbox);
      ruleLabel.appendChild(document.createTextNode("Remember merchant rule"));

      const saveBtn = createEl("button", "btn btn-primary btn-sm", "Save");
      saveBtn.type = "button";

      const handleSave = async () => {
        const chosenCategory = select.value;
        if (!chosenCategory) {
          showToast("Select a category first.", "amber");
          select.focus();
          return;
        }

        saveBtn.disabled = true;
        saveBtn.textContent = "Saving\u2026";
        try {
          const result = await apiFetch(`/api/review/${encodeURIComponent(item.tx_id)}/categorize`, {
            method: "POST",
            body: {
              category_id: chosenCategory,
              create_rule: ruleCheckbox.checked,
            },
          });

          const retro = Number(result.retroactive_count || 0);
          if (result.rule_created && retro > 0) {
            showToast(
              `Categorized + rule learned, updated ${retro} matching transaction${retro === 1 ? "" : "s"}`,
              "emerald"
            );
          } else if (result.rule_created) {
            showToast("Categorized + merchant rule learned", "emerald");
          } else {
            showToast("Transaction categorized", "emerald");
          }

          await loadUnlockedData();
        } catch (err) {
          showToast(err.message || "Failed to save category", "rose");
          saveBtn.disabled = false;
          saveBtn.textContent = "Save";
        }
      };

      saveBtn.addEventListener("click", handleSave);
      card.addEventListener("click", () => {
        selectReviewCard(index);
      });

      controls.appendChild(select);
      controls.appendChild(ruleLabel);
      controls.appendChild(saveBtn);

      right.appendChild(controls);
      card.appendChild(left);
      card.appendChild(right);
      els.reviewList.appendChild(card);
    });
    renderHolderReview();
  }

  function selectReviewCard(index) {
    const cards = Array.from(els.reviewList.querySelectorAll(".review-card"));
    if (cards.length === 0) return;
    const clamped = Math.max(0, Math.min(index, cards.length - 1));
    state.selectedReviewIndex = clamped;
    cards.forEach((card, i) => {
      card.classList.toggle("is-selected", i === clamped);
    });
    cards[clamped].scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  /* --------------------------------------------------------------------------
   * Render: Transactions Tab
   * ------------------------------------------------------------------------ */

  function getTransactionFilterParams() {
    return {
      q: els.txSearchQ ? (els.txSearchQ.value || "").trim() : "",
      account_id: els.txFilterAccount ? els.txFilterAccount.value || null : null,
      category_id: els.txFilterCategory ? els.txFilterCategory.value || null : null,
      period: els.txFilterPeriod ? els.txFilterPeriod.value || null : null,
      direction: els.txFilterDirection ? els.txFilterDirection.value || null : null,
    };
  }

  function buildTransactionsQueryUrl() {
    const params = getTransactionFilterParams();
    const qs = new URLSearchParams();
    if (params.q) qs.set("q", params.q);
    if (params.account_id) qs.set("account_id", params.account_id);
    if (params.category_id) qs.set("category_id", params.category_id);
    if (params.period) qs.set("period", params.period);
    if (params.direction) qs.set("direction", params.direction);
    const queryStr = qs.toString();
    return queryStr ? `/api/transactions?${queryStr}` : "/api/transactions";
  }

  function populateTransactionFilters() {
    const d = state.dashboard;
    const accounts = d && Array.isArray(d.accounts) ? d.accounts : [];
    const categories =
      (state.review && Array.isArray(state.review.categories) && state.review.categories) ||
      (d && Array.isArray(d.categories) && d.categories) ||
      [];
    const availablePeriods =
      d && Array.isArray(d.available_periods)
        ? d.available_periods.filter((p) => /^\d{4}-\d{2}$/.test(String(p)))
        : [];

    if (els.txFilterAccount) {
      const prev = els.txFilterAccount.value;
      clearNode(els.txFilterAccount);
      const allOpt = document.createElement("option");
      allOpt.value = "";
      allOpt.textContent = "All Accounts";
      els.txFilterAccount.appendChild(allOpt);
      for (const acc of accounts) {
        const opt = document.createElement("option");
        opt.value = acc.account_id;
        opt.textContent = acc.display_label;
        if (prev && acc.account_id === prev) opt.selected = true;
        els.txFilterAccount.appendChild(opt);
      }
    }

    if (els.txFilterCategory) {
      const prev = els.txFilterCategory.value;
      clearNode(els.txFilterCategory);
      const allOpt = document.createElement("option");
      allOpt.value = "";
      allOpt.textContent = "All Categories";
      els.txFilterCategory.appendChild(allOpt);
      for (const cat of categories) {
        const opt = document.createElement("option");
        opt.value = cat.category_id;
        opt.textContent = cat.name || formatCategoryLabel(cat.category_id);
        if (prev && cat.category_id === prev) opt.selected = true;
        els.txFilterCategory.appendChild(opt);
      }
    }

    if (els.txFilterPeriod) {
      const prev = els.txFilterPeriod.value;
      clearNode(els.txFilterPeriod);
      const allOpt = document.createElement("option");
      allOpt.value = "";
      allOpt.textContent = "All Periods";
      els.txFilterPeriod.appendChild(allOpt);
      for (const period of availablePeriods) {
        const opt = document.createElement("option");
        opt.value = period;
        opt.textContent = formatPeriodLabel(period);
        if (prev && period === prev) opt.selected = true;
        els.txFilterPeriod.appendChild(opt);
      }
    }
  }

  async function loadTransactions() {
    try {
      const data = await apiFetch(buildTransactionsQueryUrl());
      state.transactions = data;
      renderTransactions();
    } catch (err) {
      showToast(err.message || "Failed to load transactions.", "rose");
    }
  }

  function renderTransactions() {
    if (!els.txTableBody) return;
    clearNode(els.txTableBody);

    const data = state.transactions;
    const items = data && Array.isArray(data.items) ? data.items : [];
    const totalCount = data && typeof data.total_count === "number" ? data.total_count : items.length;
    const netCents = data && typeof data.filtered_net_cents === "number" ? data.filtered_net_cents : 0;

    if (els.txSummaryLine) {
      const netText = formatCents(netCents, { showPlus: netCents > 0 });
      els.txSummaryLine.textContent = `${totalCount} ${totalCount === 1 ? "transaction" : "transactions"} \u00b7 Net ${netText}`;
    }

    if (items.length === 0) {
      const tr = document.createElement("tr");
      const td = createEl(
        "td",
        "table-empty-cell",
        "No transactions match the current filters."
      );
      td.colSpan = 7;
      tr.appendChild(td);
      els.txTableBody.appendChild(tr);
      return;
    }

    const categories =
      (state.review && Array.isArray(state.review.categories) && state.review.categories) ||
      (state.dashboard && Array.isArray(state.dashboard.categories) && state.dashboard.categories) ||
      [];

    for (const tx of items) {
      const tr = document.createElement("tr");

      // Date
      tr.appendChild(createEl("td", "mono-subtle", tx.tx_date || "\u2014"));

      // Account
      tr.appendChild(createEl("td", "mono-subtle", tx.account_label || tx.account_id || "\u2014"));

      // Merchant / Description + inline Note input
      const merchantTd = document.createElement("td");
      const primaryName = tx.normalized_merchant || tx.raw_description || "Unknown Merchant";
      merchantTd.appendChild(createEl("div", "tx-merchant", primaryName));
      if (tx.raw_description && tx.normalized_merchant && tx.raw_description !== tx.normalized_merchant) {
        merchantTd.appendChild(createEl("div", "tx-raw", tx.raw_description));
      }
      if (tx.note) {
        merchantTd.appendChild(createEl("div", "tx-note", tx.note));
      }
      if (Array.isArray(tx.tags) && tx.tags.length > 0) {
        merchantTd.appendChild(buildTagChips(tx.tags));
      }
      tr.appendChild(merchantTd);

      // Inline Category select
      const catTd = document.createElement("td");
      const catSelect = buildCategorySelect(categories, tx.category_id);
      catSelect.style.minWidth = "140px";
      catTd.appendChild(catSelect);
      tr.appendChild(catTd);

      // Reimbursable checkbox
      const reimbTd = document.createElement("td");
      const reimbCheck = document.createElement("input");
      reimbCheck.type = "checkbox";
      reimbCheck.checked = Boolean(tx.is_reimbursable);
      reimbCheck.setAttribute("aria-label", `Reimbursable for ${primaryName}`);
      reimbTd.appendChild(reimbCheck);
      tr.appendChild(reimbTd);

      // Strict +/- user-perspective Amount
      const userAmt =
        typeof tx.user_amount_cents === "number" ? tx.user_amount_cents : tx.amount_cents;
      const isTransfer =
        tx.direction === "transfer" || tx.category_id === "internal_transfer";
      let amtClass = "col-right money";
      let amtText;
      if (isTransfer) {
        amtClass = "col-right money mono-subtle";
        amtText = `\u2194 ${formatCents(Math.abs(userAmt))}`;
      } else if (userAmt > 0) {
        amtClass = "col-right money text-emerald";
        amtText = formatCents(userAmt, { showPlus: true });
      } else {
        amtClass = "col-right money text-rose";
        amtText = formatCents(userAmt);
      }
      tr.appendChild(createEl("td", amtClass, amtText));

      // Action Save button
      const actionTd = createEl("td", "col-right");
      const saveBtn = createEl("button", "btn btn-primary btn-sm", "Save");
      saveBtn.type = "button";
      saveBtn.addEventListener("click", async () => {
        const nextCat = catSelect.value || null;
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving\u2026";
        try {
          await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}`, {
            method: "PATCH",
            body: {
              category_id: nextCat,
              is_reimbursable: reimbCheck.checked,
              create_rule: false,
            },
          });
          showToast("Transaction updated.", "emerald");
          await loadUnlockedData();
        } catch (err) {
          showToast(err.message || "Failed to update transaction.", "rose");
          saveBtn.disabled = false;
          saveBtn.textContent = "Save";
        }
      });
      const detailId = `tx-detail-${tx.tx_id}`;
      const detailsBtn = createEl("button", "btn btn-ghost btn-sm", "Details");
      detailsBtn.type = "button";
      detailsBtn.setAttribute("aria-expanded", "false");
      detailsBtn.setAttribute("aria-label", `Tags, note and split for ${primaryName}`);
      let detailRow = null;
      const openDetails = () => {
        detailRow = buildTxDetailRow(tx, () => {
          state.txExpanded.add(tx.tx_id);
          loadTransactions();
        });
        detailRow.id = detailId;
        tr.after(detailRow);
        detailsBtn.setAttribute("aria-expanded", "true");
        detailsBtn.setAttribute("aria-controls", detailId);
        detailsBtn.textContent = "Hide";
        state.txExpanded.add(tx.tx_id);
      };
      detailsBtn.addEventListener("click", () => {
        if (detailRow) {
          detailRow.remove();
          detailRow = null;
          detailsBtn.setAttribute("aria-expanded", "false");
          detailsBtn.removeAttribute("aria-controls");
          detailsBtn.textContent = "Details";
          state.txExpanded.delete(tx.tx_id);
        } else {
          openDetails();
        }
      });
      const actionGroup = createEl("div", "tx-actions");
      actionGroup.appendChild(detailsBtn);
      actionGroup.appendChild(saveBtn);
      actionTd.appendChild(actionGroup);
      tr.appendChild(actionTd);

      els.txTableBody.appendChild(tr);
      if (state.txExpanded.has(tx.tx_id)) openDetails();
    }
  }

  async function handleTxFilterSubmit(event) {
    event.preventDefault();
    await loadTransactions();
  }

  async function handleTxExport() {
    if (state.txExporting || !els.btnTxExport) return;
    state.txExporting = true;
    els.btnTxExport.disabled = true;
    els.btnTxExport.textContent = "Exporting\u2026";
    try {
      const params = getTransactionFilterParams();
      const res = await apiFetch("/api/transactions/export", {
        method: "POST",
        body: params,
      });
      const count = Number(res.row_count || 0);
      showToast(
        `Exported ${count} ${count === 1 ? "row" : "rows"} to Exports/${res.filename}`,
        "emerald"
      );
    } catch (err) {
      showToast(err.message || "CSV export failed.", "rose");
    } finally {
      state.txExporting = false;
      els.btnTxExport.disabled = false;
      els.btnTxExport.textContent = "Export CSV";
    }
  }

  /* --------------------------------------------------------------------------
   * Render: Accounts & Statements Tab
   * ------------------------------------------------------------------------ */

  function reconPillForStatus(status) {
    if (status === "reconciled") return { cls: "pill pill-emerald", label: "Reconciled" };
    if (status === "mismatch") return { cls: "pill pill-rose", label: "Mismatch" };
    if (status === "pending") return { cls: "pill pill-amber", label: "Pending" };
    return { cls: "pill pill-muted", label: status ? formatAccountType(status) : "No Statements" };
  }

  // A wrong guess can be corrected, but only within its side: stored balances carry the sign.
  const ASSET_TYPES = ["checking", "savings", "cash", "brokerage_cash", "brokerage", "retirement"];
  const LIABILITY_TYPES = ["credit_card", "loan", "mortgage"];

  function accountTypeSelect(acc) {
    const choices = acc.account_class === "liability" ? LIABILITY_TYPES : ASSET_TYPES;
    const select = createEl("select", "review-select");
    select.setAttribute("aria-label", `Account type for ${acc.display_label}`);
    for (const t of choices) {
      const opt = createEl("option", null, formatAccountType(t));
      opt.value = t;
      opt.selected = t === acc.account_type;
      select.appendChild(opt);
    }
    select.addEventListener("change", async () => {
      select.disabled = true;
      try {
        await apiFetch(`/api/accounts/${encodeURIComponent(acc.account_id)}`, {
          method: "PATCH",
          body: { account_type: select.value },
        });
        showToast(`${acc.display_label} is now ${formatAccountType(select.value)}.`, "emerald");
        await loadUnlockedData();
      } catch (err) {
        select.value = acc.account_type;
        showToast(err.message || "Could not change the account type.", "rose");
      } finally {
        select.disabled = false;
      }
    });
    return select;
  }

  function renderAccountsAndStatements() {
    const d = state.dashboard;
    if (!d) return;

    const accounts = Array.isArray(d.accounts) ? d.accounts : [];
    const statements = Array.isArray(d.statements) ? d.statements : [];

    // Index latest statement by account_id
    const latestStmtByAccount = new Map();
    const accountLabelMap = new Map();
    for (const acc of accounts) {
      accountLabelMap.set(acc.account_id, acc.display_label);
    }
    for (const stmt of statements) {
      const existing = latestStmtByAccount.get(stmt.account_id);
      if (!existing || String(stmt.period_end || "") > String(existing.period_end || "")) {
        latestStmtByAccount.set(stmt.account_id, stmt);
      }
    }

    // Accounts Table
    clearNode(els.accountsTableBody);
    els.accountsCount.textContent = `${accounts.length} ${accounts.length === 1 ? "account" : "accounts"}`;

    if (accounts.length === 0) {
      const tr = document.createElement("tr");
      const td = createEl("td", "table-empty-cell", "No accounts tracked yet. Add one or scan statements in Inbox/.");
      td.colSpan = 4;
      tr.appendChild(td);
      els.accountsTableBody.appendChild(tr);
    } else {
      for (const acc of accounts) {
        const tr = document.createElement("tr");

        const nameTd = document.createElement("td");
        nameTd.appendChild(createEl("div", "tx-merchant", acc.display_label));
        const subParts = [acc.institution_key];
        if (acc.last4) subParts.push(`\u2022\u2022\u2022\u2022 ${acc.last4}`);
        nameTd.appendChild(createEl("div", "account-sub mono-subtle", subParts.filter(Boolean).join(" \u00b7 ")));
        tr.appendChild(nameTd);

        const typeTd = document.createElement("td");
        typeTd.appendChild(accountTypeSelect(acc));
        tr.appendChild(typeTd);

        const reconTd = document.createElement("td");
        const latestStmt = latestStmtByAccount.get(acc.account_id);
        const pillInfo = reconPillForStatus(latestStmt ? latestStmt.recon_status : null);
        reconTd.appendChild(createEl("span", pillInfo.cls, pillInfo.label));
        tr.appendChild(reconTd);

        const balClass = Number(acc.balance_cents) < 0 ? "col-right money text-rose" : "col-right money";
        tr.appendChild(createEl("td", balClass, formatCents(acc.balance_cents)));

        els.accountsTableBody.appendChild(tr);
      }
    }

    // Statements Table
    clearNode(els.statementsTableBody);
    if (statements.length === 0) {
      els.statementsPanel.hidden = true;
      return;
    }

    els.statementsPanel.hidden = false;
    els.statementsCount.textContent = `${statements.length} statement${statements.length === 1 ? "" : "s"}`;

    const sortedStmts = [...statements].sort((a, b) =>
      String(b.period_end || "").localeCompare(String(a.period_end || ""))
    );

    for (const stmt of sortedStmts) {
      const tr = document.createElement("tr");
      const accName = accountLabelMap.get(stmt.account_id) || stmt.account_id;
      tr.appendChild(createEl("td", "tx-merchant", accName));
      tr.appendChild(
        createEl("td", "mono-subtle", `${stmt.period_start || "\u2014"} \u2192 ${stmt.period_end || "\u2014"}`)
      );

      const statusTd = document.createElement("td");
      const pillInfo = reconPillForStatus(stmt.recon_status);
      statusTd.appendChild(createEl("span", pillInfo.cls, pillInfo.label));
      tr.appendChild(statusTd);

      const delta = Number(stmt.recon_delta_cents || 0);
      const deltaClass = delta !== 0 ? "col-right money text-rose" : "col-right money text-muted";
      tr.appendChild(createEl("td", deltaClass, formatCents(delta)));

      els.statementsTableBody.appendChild(tr);
    }
  }

  /* --------------------------------------------------------------------------
   * Render: Advisor Tab & Privacy Firewall
   * ------------------------------------------------------------------------ */

  function renderAdvisor() {
    const h = state.advisorHealth;
    if (!h) return;

    els.advisorAsOf.textContent = formatTimestamp(h.as_of);

    const score = Number(h.health_score ?? 0);
    els.advisorHealthScore.textContent = `${score} / 100`;
    if (score >= 80) {
      els.advisorHealthPill.className = "pill pill-emerald";
      els.advisorHealthPill.textContent = "Strong";
    } else if (score >= 55) {
      els.advisorHealthPill.className = "pill pill-amber";
      els.advisorHealthPill.textContent = "Fair";
    } else {
      els.advisorHealthPill.className = "pill pill-rose";
      els.advisorHealthPill.textContent = "Needs Attention";
    }

    const runway = Number(h.emergency_runway_months ?? 0);
    els.advisorRunway.textContent = `${runway} ${runway === 1 ? "month" : "months"}`;
    els.advisorLiquid.textContent = `Liquid: ${formatCents(h.liquid_balance_cents)}`;

    els.advisorFees.textContent = formatCents(h.fees_interest_cents);
    els.advisorFees.classList.toggle("text-rose", Number(h.fees_interest_cents) > 0);
    els.advisorIncomeSub.textContent = `Income: ${formatCents(h.income_cents)}`;

    // 50/30/20 Allocation + Debt
    clearNode(els.advisorAllocation);
    const rows = [
      { label: "Needs (Target \u2264 50%)", pct: Number(h.needs_pct ?? 0), cents: h.needs_cents },
      { label: "Wants (Target \u2264 30%)", pct: Number(h.wants_pct ?? 0), cents: h.wants_cents },
      { label: "Savings (Target \u2265 20%)", pct: Number(h.savings_pct ?? 0), cents: h.savings_cents },
      { label: "Debt Service", pct: Number(h.debt_pct ?? 0), cents: h.debt_cents },
    ];
    for (const item of rows) {
      const row = createEl("div", "cat-row");
      const top = createEl("div", "cat-row-top");
      const nameWrap = createEl("div", "cat-name-wrap");
      nameWrap.appendChild(createEl("span", "cat-name", item.label));
      nameWrap.appendChild(createEl("span", "pill", `${item.pct}%`));
      top.appendChild(nameWrap);
      top.appendChild(createEl("span", "cat-amount money", formatCents(item.cents)));

      const bar = document.createElement("progress");
      bar.className = "cat-progress";
      bar.max = 100;
      bar.value = Math.max(0, Math.min(100, item.pct));
      bar.setAttribute("aria-label", `${item.label} percentage`);

      row.appendChild(top);
      row.appendChild(bar);
      els.advisorAllocation.appendChild(row);
    }

    // Grounded Recommendations
    clearNode(els.advisorRecsList);
    const recs = Array.isArray(h.recommendations) ? h.recommendations : [];
    els.advisorRecsCount.textContent = `${recs.length} ${recs.length === 1 ? "item" : "items"}`;
    if (recs.length === 0) {
      els.advisorRecsList.appendChild(
        createEl("p", "muted-copy", "All financial health benchmarks are on track.")
      );
    } else {
      for (const rec of recs) {
        const box = createEl("div", "card panel-card");
        box.style.padding = "14px 16px";
        const head = createEl("div", "panel-header");
        head.style.marginBottom = "6px";
        head.appendChild(createEl("span", "panel-title", rec.title));

        const pillCls =
          rec.severity === "action"
            ? "pill pill-rose"
            : rec.severity === "warn"
              ? "pill pill-amber"
              : "pill pill-muted";
        head.appendChild(createEl("span", pillCls, String(rec.severity || "info").toUpperCase()));
        box.appendChild(head);
        box.appendChild(createEl("p", "muted-copy", rec.detail));
        els.advisorRecsList.appendChild(box);
      }
    }

    // Tier-1 Zero-PII Research Topics
    clearNode(els.advisorTopicsList);
    const topics = Array.isArray(h.tier1_research_topics) ? h.tier1_research_topics : [];
    if (topics.length === 0) {
      els.advisorTopicsList.appendChild(
        createEl("p", "muted-copy", "No research topics available.")
      );
    } else {
      for (const topic of topics) {
        const box = createEl("div", "card panel-card");
        box.style.padding = "14px 16px";
        const head = createEl("div", "panel-header");
        head.style.marginBottom = "6px";
        head.appendChild(createEl("span", "panel-title", topic.title));

        const copyBtn = createEl("button", "btn btn-ghost btn-sm", "Copy Query");
        copyBtn.type = "button";
        copyBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(topic.anonymous_query || "");
            showToast(`Copied zero-PII query: "${topic.title}"`, "emerald");
          } catch (_err) {
            showToast("Unable to access clipboard; copy the query manually.", "amber");
          }
        });
        head.appendChild(copyBtn);

        box.appendChild(head);
        box.appendChild(createEl("p", "muted-copy", topic.why_relevant));
        const queryCode = createEl("code", "mono-subtle", topic.anonymous_query);
        queryCode.style.display = "block";
        queryCode.style.marginTop = "8px";
        box.appendChild(queryCode);
        els.advisorTopicsList.appendChild(box);
      }
    }

    renderAdvisorOllamaStatus();
    renderAdvisorNetWorth();
    renderAdvisorManualBalances();
    renderAdvisorPayroll();
    renderAdvisorDebtPlan();
    renderAdvisorSubscriptions();
    renderAdvisorBudgets();
  }

  function renderAdvisorOllamaStatus() {
    const status = state.advisorOllamaStatus;
    const available = Boolean(status && status.available);
    const modelInstalled = Boolean(status && status.model_installed);
    const defaultModel = (status && status.model) || "gemma4:e4b-it-qat";
    const installedModels =
      status && Array.isArray(status.installed_models) ? status.installed_models : [];

    if (els.advisorOllamaBadge) {
      if (available && modelInstalled) {
        els.advisorOllamaBadge.className = "pill pill-emerald";
        els.advisorOllamaBadge.textContent = `Local Ollama Ready (${defaultModel})`;
      } else if (available) {
        els.advisorOllamaBadge.className = "pill pill-amber";
        els.advisorOllamaBadge.textContent = `Ollama Connected (${installedModels.length} models)`;
      } else {
        els.advisorOllamaBadge.className = "pill pill-muted";
        els.advisorOllamaBadge.textContent = "Offline Deterministic";
      }
    }

    const dotClass =
      available && (modelInstalled || installedModels.length > 0)
        ? "chat-status-dot is-ready"
        : available
          ? "chat-status-dot is-warn"
          : "chat-status-dot";
    if (els.chatFabDot) els.chatFabDot.className = dotClass;
    if (els.chatHeaderDot) els.chatHeaderDot.className = dotClass;

    if (els.chatStatusText) {
      if (available && (modelInstalled || installedModels.length > 0)) {
        els.chatStatusText.textContent = "Local Ollama Ready \u2022 Zero Cloud";
      } else if (available) {
        els.chatStatusText.textContent = `Pull ${defaultModel} or use Deterministic`;
      } else {
        els.chatStatusText.textContent = "Offline Deterministic \u2022 Zero Cloud";
      }
    }

    if (els.chatModelSelect) {
      const prevSelection = state.chatSelectedModel;
      clearNode(els.chatModelSelect);

      const chatModels = installedModels.filter((m) => !String(m).toLowerCase().includes("embed"));
      const orderedModels = [];
      if (available && modelInstalled && chatModels.includes(defaultModel)) {
        orderedModels.push(defaultModel);
      }
      for (const m of chatModels) {
        if (!orderedModels.includes(m)) orderedModels.push(m);
      }

      for (const m of orderedModels) {
        const opt = document.createElement("option");
        opt.value = `ollama:${m}`;
        opt.textContent = `Ollama \u00b7 ${m}`;
        els.chatModelSelect.appendChild(opt);
      }

      const detOpt = document.createElement("option");
      detOpt.value = "deterministic";
      detOpt.textContent = "Deterministic (Instant, No LLM)";
      els.chatModelSelect.appendChild(detOpt);

      const allValues = Array.from(els.chatModelSelect.options).map((o) => o.value);
      if (prevSelection && allValues.includes(prevSelection)) {
        els.chatModelSelect.value = prevSelection;
      } else if (orderedModels.length > 0) {
        els.chatModelSelect.value = `ollama:${orderedModels[0]}`;
      } else {
        els.chatModelSelect.value = "deterministic";
      }
      state.chatSelectedModel = els.chatModelSelect.value;
    }
  }

  function renderAdvisorNetWorth() {
    const nw = state.advisorNetWorth;
    if (!nw || !els.advisorNwAssets) return;
    els.advisorNwAsOf.textContent = formatTimestamp(nw.as_of);
    els.advisorNwAssets.textContent = formatCents(nw.total_assets_cents);
    els.advisorNwLiabilities.textContent = formatCents(nw.total_liabilities_cents);
    els.advisorNwTotal.textContent = formatCents(nw.net_worth_cents);
    els.advisorNwTotal.classList.toggle("text-rose", Number(nw.net_worth_cents) < 0);
    els.advisorNwTotal.classList.toggle("text-emerald", Number(nw.net_worth_cents) > 0);
  }

  function renderAdvisorManualBalances() {
    if (!els.advisorManualList) return;
    clearNode(els.advisorManualList);

    const items =
      state.advisorManualBalances && Array.isArray(state.advisorManualBalances.items)
        ? state.advisorManualBalances.items
        : [];
    if (els.advisorManualCount) {
      els.advisorManualCount.textContent = `${items.length} ${items.length === 1 ? "item" : "items"}`;
    }

    if (items.length === 0) {
      els.advisorManualList.appendChild(
        createEl(
          "p",
          "muted-copy",
          "No manual assets or loans added yet. Add 401(k), home equity, or loans above to complete your net worth."
        )
      );
      return;
    }

    for (const item of items) {
      const row = createEl("div", "card panel-card");
      row.style.padding = "10px 14px";
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.alignItems = "center";
      row.style.gap = "12px";
      row.style.flexWrap = "wrap";

      const left = createEl("div");
      left.style.display = "flex";
      left.style.alignItems = "center";
      left.style.gap = "8px";
      left.style.flexWrap = "wrap";
      left.appendChild(createEl("span", "panel-title", item.label));

      const isLiability = item.item_class === "liability";
      left.appendChild(
        createEl(
          "span",
          isLiability ? "pill pill-rose" : "pill pill-emerald",
          isLiability ? "Liability" : "Asset"
        )
      );
      left.appendChild(createEl("span", "pill pill-muted", formatAccountType(item.item_type)));

      if (Number(item.apr_bps) > 0) {
        left.appendChild(
          createEl("span", "mono-subtle", `${(Number(item.apr_bps) / 100).toFixed(2)}% APR`)
        );
      }
      if (Number(item.min_payment_cents) > 0) {
        left.appendChild(
          createEl("span", "mono-subtle money", `Min ${formatCents(item.min_payment_cents)}/mo`)
        );
      }

      const right = createEl("div");
      right.style.display = "flex";
      right.style.alignItems = "center";
      right.style.gap = "10px";
      right.appendChild(
        createEl(
          "span",
          isLiability ? "cat-amount money text-rose" : "cat-amount money text-emerald",
          formatCents(item.balance_cents)
        )
      );

      const removeBtn = createEl("button", "btn btn-ghost btn-sm", "Remove");
      removeBtn.type = "button";
      removeBtn.addEventListener("click", () => {
        handleManualBalanceDelete(item.item_id, item.label);
      });
      right.appendChild(removeBtn);

      row.appendChild(left);
      row.appendChild(right);
      els.advisorManualList.appendChild(row);
    }
  }

  function renderAdvisorPayroll() {
    if (!els.advisorPayrollBadge || !els.advisorPayrollSummary) return;
    const profile = state.advisorPayroll && state.advisorPayroll.profile;
    const h = state.advisorHealth;

    if (!profile) {
      els.advisorPayrollBadge.className = "pill pill-muted";
      els.advisorPayrollBadge.textContent = "Not Configured";
      els.advisorPayrollSummary.hidden = true;
      return;
    }

    els.advisorPayrollBadge.className = "pill pill-emerald";
    els.advisorPayrollBadge.textContent = formatAccountType(profile.cadence || "biweekly");
    els.advisorPayrollSummary.hidden = false;

    if (els.advisorTrueSavingsRate) {
      els.advisorTrueSavingsRate.textContent =
        h && typeof h.true_savings_rate_pct === "number" ? `${h.true_savings_rate_pct}%` : "\u2014";
    }
    if (els.advisorPretaxSavings) {
      els.advisorPretaxSavings.textContent =
        h && typeof h.pretax_savings_monthly_cents === "number"
          ? `${formatCents(h.pretax_savings_monthly_cents)}/mo`
          : "\u2014";
    }

    if (els.payrollGross && document.activeElement !== els.payrollGross) {
      els.payrollGross.value = (Number(profile.gross_pay_cents || 0) / 100).toFixed(2);
    }
    if (els.payroll401k && document.activeElement !== els.payroll401k) {
      els.payroll401k.value = (Number(profile.pre_tax_401k_cents || 0) / 100).toFixed(2);
    }
    if (els.payrollHsa && document.activeElement !== els.payrollHsa) {
      els.payrollHsa.value = (Number(profile.pre_tax_hsa_cents || 0) / 100).toFixed(2);
    }
    if (els.payrollCadence && document.activeElement !== els.payrollCadence) {
      els.payrollCadence.value = profile.cadence || "biweekly";
    }
  }

  function getManualLiabilities() {
    const items =
      state.advisorManualBalances && Array.isArray(state.advisorManualBalances.items)
        ? state.advisorManualBalances.items
        : [];
    return items.filter(
      (item) => item.item_class === "liability" && Number(item.balance_cents) > 0
    );
  }

  function renderAdvisorDebtPlan() {
    if (!els.advisorDebtEmpty || !els.advisorDebtResult) return;
    const liabilities = getManualLiabilities();
    if (liabilities.length === 0) {
      els.advisorDebtEmpty.textContent =
        "Add a liability with APR & minimum payment in Manual Assets & Loans above to compare Avalanche vs. Snowball.";
      els.advisorDebtEmpty.hidden = false;
      els.advisorDebtResult.hidden = true;
      return;
    }

    const plan = state.advisorDebtPlan;
    if (!plan) {
      els.advisorDebtEmpty.textContent = `Ready to compare ${liabilities.length} saved ${liabilities.length === 1 ? "liability" : "liabilities"}. Click Compare Strategies.`;
      els.advisorDebtEmpty.hidden = false;
      els.advisorDebtResult.hidden = true;
      return;
    }

    els.advisorDebtEmpty.hidden = true;
    els.advisorDebtResult.hidden = false;

    const av = plan.avalanche || {};
    const sb = plan.snowball || {};
    const avMonths = Number(av.months_to_payoff ?? 0);
    const sbMonths = Number(sb.months_to_payoff ?? 0);

    els.debtAvalancheMonths.textContent = `${avMonths} ${avMonths === 1 ? "mo" : "mos"}`;
    els.debtAvalancheInterest.textContent = `Interest: ${formatCents(av.total_interest_cents ?? 0)}`;
    els.debtSnowballMonths.textContent = `${sbMonths} ${sbMonths === 1 ? "mo" : "mos"}`;
    els.debtSnowballInterest.textContent = `Interest: ${formatCents(sb.total_interest_cents ?? 0)}`;

    const savedCents = Number(plan.interest_saved_by_avalanche_cents ?? 0);
    els.debtInterestSaved.textContent = formatCents(savedCents);
    els.debtInterestSaved.classList.toggle("text-emerald", savedCents >= 0);
    els.debtInterestSaved.classList.toggle("text-rose", savedCents < 0);
  }

  async function handleManualBalanceAdd(event) {
    event.preventDefault();
    const label = (els.manualLabel.value || "").trim();
    const itemClass = els.manualClass.value || "asset";
    const itemType = els.manualType.value || "401k";
    const balanceDollars = Number(els.manualBalance.value);
    const aprPct = els.manualApr.value === "" ? 0 : Number(els.manualApr.value);
    const minPaymentDollars =
      els.manualMinPayment.value === "" ? 0 : Number(els.manualMinPayment.value);

    if (!label) {
      showToast("Enter a label for the manual balance.", "amber");
      els.manualLabel.focus();
      return;
    }
    if (!Number.isFinite(balanceDollars) || balanceDollars < 0) {
      showToast("Enter a non-negative balance.", "amber");
      els.manualBalance.focus();
      return;
    }
    if (!Number.isFinite(aprPct) || aprPct < 0 || aprPct > 100) {
      showToast("Enter an APR between 0% and 100%.", "amber");
      els.manualApr.focus();
      return;
    }
    if (!Number.isFinite(minPaymentDollars) || minPaymentDollars < 0) {
      showToast("Enter a non-negative minimum payment.", "amber");
      els.manualMinPayment.focus();
      return;
    }

    const balanceCents = Math.round(balanceDollars * 100);
    const aprBps = Math.round(aprPct * 100);
    const minPaymentCents = Math.round(minPaymentDollars * 100);

    els.btnManualAdd.disabled = true;
    els.btnManualAdd.textContent = "Adding\u2026";
    try {
      await apiFetch("/api/advisor/manual-balances", {
        method: "POST",
        body: {
          label,
          item_class: itemClass,
          item_type: itemType,
          balance_cents: balanceCents,
          apr_bps: aprBps,
          min_payment_cents: minPaymentCents,
        },
      });
      const [manualBalances, netWorth] = await Promise.all([
        apiFetch("/api/advisor/manual-balances"),
        apiFetch("/api/advisor/net-worth"),
      ]);
      state.advisorManualBalances = manualBalances;
      state.advisorNetWorth = netWorth;
      state.advisorDebtPlan = null;
      els.formManualBalance.reset();
      renderAdvisorNetWorth();
      renderAdvisorManualBalances();
      renderAdvisorDebtPlan();
      showToast(`Added "${label}" (${formatCents(balanceCents)}).`, "emerald");
    } catch (err) {
      showToast(err.message || "Could not save manual balance.", "rose");
    } finally {
      els.btnManualAdd.disabled = false;
      els.btnManualAdd.textContent = "Add";
    }
  }

  async function handleManualBalanceDelete(itemId, label) {
    try {
      await apiFetch(`/api/advisor/manual-balances/${encodeURIComponent(itemId)}`, {
        method: "DELETE",
      });
      const [manualBalances, netWorth] = await Promise.all([
        apiFetch("/api/advisor/manual-balances"),
        apiFetch("/api/advisor/net-worth"),
      ]);
      state.advisorManualBalances = manualBalances;
      state.advisorNetWorth = netWorth;
      state.advisorDebtPlan = null;
      renderAdvisorNetWorth();
      renderAdvisorManualBalances();
      renderAdvisorDebtPlan();
      showToast(`Removed "${label}".`, "emerald");
    } catch (err) {
      showToast(err.message || "Could not remove manual balance.", "rose");
    }
  }

  async function handlePayrollSave(event) {
    event.preventDefault();
    const grossDollars = Number(els.payrollGross.value);
    const k401Dollars = els.payroll401k.value === "" ? 0 : Number(els.payroll401k.value);
    const hsaDollars = els.payrollHsa.value === "" ? 0 : Number(els.payrollHsa.value);
    const cadence = els.payrollCadence.value || "biweekly";

    if (!Number.isFinite(grossDollars) || grossDollars <= 0) {
      showToast("Enter a positive gross paycheck amount.", "amber");
      els.payrollGross.focus();
      return;
    }
    if (!Number.isFinite(k401Dollars) || k401Dollars < 0) {
      showToast("Enter a non-negative 401(k) contribution.", "amber");
      els.payroll401k.focus();
      return;
    }
    if (!Number.isFinite(hsaDollars) || hsaDollars < 0) {
      showToast("Enter a non-negative HSA contribution.", "amber");
      els.payrollHsa.focus();
      return;
    }

    els.btnPayrollSave.disabled = true;
    els.btnPayrollSave.textContent = "Saving\u2026";
    try {
      await apiFetch("/api/advisor/payroll", {
        method: "POST",
        body: {
          gross_pay_cents: Math.round(grossDollars * 100),
          pre_tax_401k_cents: Math.round(k401Dollars * 100),
          pre_tax_hsa_cents: Math.round(hsaDollars * 100),
          cadence,
        },
      });
      const [payroll, health] = await Promise.all([
        apiFetch("/api/advisor/payroll"),
        apiFetch("/api/advisor/health"),
      ]);
      state.advisorPayroll = payroll;
      state.advisorHealth = health;
      renderAdvisor();
      showToast("Pre-tax payroll profile saved.", "emerald");
    } catch (err) {
      showToast(err.message || "Could not save payroll profile.", "rose");
    } finally {
      els.btnPayrollSave.disabled = false;
      els.btnPayrollSave.textContent = "Save Payroll";
    }
  }

  async function handleDebtPlanCompare(event) {
    event.preventDefault();
    const liabilities = getManualLiabilities();
    if (liabilities.length === 0) {
      state.advisorDebtPlan = null;
      renderAdvisorDebtPlan();
      showToast("Add a liability with APR & minimum payment first.", "amber");
      return;
    }

    const extraDollars = els.debtExtraPayment.value === "" ? 0 : Number(els.debtExtraPayment.value);
    if (!Number.isFinite(extraDollars) || extraDollars < 0) {
      showToast("Enter a non-negative extra monthly payment.", "amber");
      els.debtExtraPayment.focus();
      return;
    }

    const debts = liabilities.map((item) => ({
      name: item.label,
      balance_cents: Number(item.balance_cents),
      apr_bps: Number(item.apr_bps || 0),
      min_payment_cents: Number(item.min_payment_cents || 0),
    }));

    els.btnDebtCompare.disabled = true;
    els.btnDebtCompare.textContent = "Calculating\u2026";
    try {
      const comparison = await apiFetch("/api/advisor/debt-plan", {
        method: "POST",
        body: {
          debts,
          extra_monthly_cents: Math.round(extraDollars * 100),
        },
      });
      state.advisorDebtPlan = comparison;
      renderAdvisorDebtPlan();
    } catch (err) {
      showToast(err.message || "Could not compare debt strategies.", "rose");
    } finally {
      els.btnDebtCompare.disabled = false;
      els.btnDebtCompare.textContent = "Compare Strategies";
    }
  }

  function renderAdvisorSubscriptions() {
    const audit = state.advisorSubscriptions;
    if (!els.advisorSubsList) return;
    clearNode(els.advisorSubsList);

    if (!audit) {
      els.advisorSubsList.appendChild(
        createEl("p", "muted-copy", "No subscription audit data available.")
      );
      return;
    }

    els.advisorSubsMonthly.textContent = `${formatCents(audit.total_monthly_cents)}/mo`;
    els.advisorSubsAnnual.textContent = `${formatCents(audit.total_annual_cents)}/yr`;
    const hikes = Number(audit.price_hike_count || 0);
    if (hikes > 0) {
      els.advisorSubsHikes.textContent = `${hikes} price ${hikes === 1 ? "hike" : "hike(s)"}`;
      els.advisorSubsHikes.hidden = false;
    } else {
      els.advisorSubsHikes.hidden = true;
    }

    const items = Array.isArray(audit.items) ? audit.items : [];
    if (items.length === 0) {
      els.advisorSubsList.appendChild(
        createEl("p", "muted-copy", "No recurring bills or subscriptions detected yet.")
      );
      return;
    }

    for (const item of items) {
      const box = createEl("div", "card panel-card");
      box.style.padding = "12px 14px";

      const head = createEl("div", "panel-header");
      head.style.marginBottom = "4px";
      const left = createEl("div");
      left.style.display = "flex";
      left.style.alignItems = "center";
      left.style.gap = "8px";
      left.style.flexWrap = "wrap";
      left.appendChild(createEl("span", "panel-title", item.merchant));
      if (Number(item.price_change_cents) > 0) {
        left.appendChild(
          createEl(
            "span",
            "pill pill-rose money",
            `+${formatCents(item.price_change_cents)} hike`
          )
        );
      }
      head.appendChild(left);
      head.appendChild(
        createEl("span", "cat-amount money", `${formatCents(item.monthly_equivalent_cents)}/mo`)
      );
      box.appendChild(head);

      const meta = createEl(
        "div",
        "mono-subtle",
        `${formatCategoryLabel(item.category_id)} \u00b7 Every ${item.cadence_days}d \u00b7 Next due ${item.next_due_date}`
      );
      box.appendChild(meta);
      els.advisorSubsList.appendChild(box);
    }
  }

  function populateBudgetCategorySelect() {
    if (!els.budgetCategorySelect) return;
    const prevValue = els.budgetCategorySelect.value;
    const categories =
      (state.review && Array.isArray(state.review.categories) && state.review.categories) ||
      (state.dashboard && Array.isArray(state.dashboard.categories) && state.dashboard.categories) ||
      [];
    clearNode(els.budgetCategorySelect);

    const placeholder = document.createElement("option");
    placeholder.value = "";
    placeholder.textContent = "Choose category\u2026";
    els.budgetCategorySelect.appendChild(placeholder);

    for (const cat of categories) {
      if (cat.group_key === "income" || cat.group_key === "transfers") continue;
      const opt = document.createElement("option");
      opt.value = cat.category_id;
      opt.textContent = cat.name || formatCategoryLabel(cat.category_id);
      if (prevValue && cat.category_id === prevValue) opt.selected = true;
      els.budgetCategorySelect.appendChild(opt);
    }
  }

  function renderAdvisorBudgets() {
    populateBudgetCategorySelect();
    if (!els.advisorBudgetsList) return;
    clearNode(els.advisorBudgetsList);

    const report = state.advisorBudgets;
    const items = report && Array.isArray(report.items) ? report.items : [];
    if (items.length === 0) {
      els.advisorBudgetsList.appendChild(
        createEl("p", "muted-copy", "No category budgets configured yet. Add a monthly limit above.")
      );
      return;
    }

    for (const b of items) {
      const row = createEl("div", "cat-row");
      const top = createEl("div", "cat-row-top");

      const nameWrap = createEl("div", "cat-name-wrap");
      nameWrap.appendChild(
        createEl("span", "cat-name", b.category_name || formatCategoryLabel(b.category_id))
      );
      const statusCls =
        b.status === "exceeded"
          ? "pill pill-rose"
          : b.status === "warning"
            ? "pill pill-amber"
            : "pill pill-emerald";
      nameWrap.appendChild(createEl("span", statusCls, `${b.status} (${b.pct_used}%)`));

      const amtText = `${formatCents(b.spent_cents)} / ${formatCents(b.limit_cents)}`;
      top.appendChild(nameWrap);
      top.appendChild(createEl("span", "cat-amount money", amtText));

      const bar = document.createElement("progress");
      bar.className = "cat-progress";
      bar.max = Math.max(1, Number(b.limit_cents || 1));
      bar.value = Math.min(Number(b.limit_cents || 1), Math.max(0, Number(b.spent_cents || 0)));
      bar.setAttribute("aria-label", `${b.category_name || b.category_id} budget utilization`);

      row.appendChild(top);
      row.appendChild(bar);
      els.advisorBudgetsList.appendChild(row);
    }
  }

  /* --------------------------------------------------------------------------
   * Enterprise Floating & Slide-Over Ask Paydar Chatbot
   * ------------------------------------------------------------------------ */

  function openChatDrawer() {
    if (!els.chatDrawer || els.screenMain.hidden) return;
    state.chatOpen = true;
    syncTopbarOffset();
    els.chatDrawer.hidden = false;
    if (els.chatFab) {
      els.chatFab.hidden = true;
      els.chatFab.setAttribute("aria-expanded", "true");
    }
    if (els.chatInput) {
      window.requestAnimationFrame(() => els.chatInput.focus());
    }
  }

  function closeChatDrawer() {
    if (!els.chatDrawer) return;
    state.chatOpen = false;
    els.chatDrawer.hidden = true;
    if (els.chatFab) {
      els.chatFab.setAttribute("aria-expanded", "false");
      els.chatFab.hidden = els.screenMain.hidden;
    }
  }

  function toggleChatDrawer() {
    if (state.chatOpen) {
      closeChatDrawer();
    } else {
      openChatDrawer();
    }
  }

  function clearChatHistory() {
    state.chatMessages = [];
    if (!els.chatMessages) return;
    const children = Array.from(els.chatMessages.children);
    for (const child of children) {
      if (child !== els.chatWelcome) {
        child.remove();
      }
    }
    if (els.chatWelcome) {
      els.chatWelcome.hidden = false;
    }
  }

  function appendInlineMarkdown(parent, text) {
    const str = String(text || "");
    const tokenRe = /(\*\*[^*]+\*\*|`[^`]+`)/g;
    let lastIndex = 0;
    let match = tokenRe.exec(str);
    while (match !== null) {
      if (match.index > lastIndex) {
        parent.appendChild(document.createTextNode(str.slice(lastIndex, match.index)));
      }
      const token = match[0];
      if (token.startsWith("**") && token.endsWith("**")) {
        parent.appendChild(createEl("strong", "", token.slice(2, -2)));
      } else if (token.startsWith("`") && token.endsWith("`")) {
        parent.appendChild(createEl("code", "mono-subtle", token.slice(1, -1)));
      }
      lastIndex = match.index + token.length;
      match = tokenRe.exec(str);
    }
    if (lastIndex < str.length) {
      parent.appendChild(document.createTextNode(str.slice(lastIndex)));
    }
  }

  function renderFormattedBubbleText(container, text) {
    const rawLines = String(text || "").split(/\r?\n/);
    let currentList = null;

    for (const rawLine of rawLines) {
      const line = rawLine.trim();
      if (!line) {
        currentList = null;
        continue;
      }
      const bulletMatch = line.match(/^(?:[\u2022\-\*]|\d+\.)\s+(.*)$/);
      if (bulletMatch) {
        if (!currentList) {
          currentList = document.createElement("ul");
          container.appendChild(currentList);
        }
        const li = document.createElement("li");
        appendInlineMarkdown(li, bulletMatch[1]);
        currentList.appendChild(li);
      } else {
        currentList = null;
        const p = document.createElement("p");
        appendInlineMarkdown(p, line);
        container.appendChild(p);
      }
    }
  }

  function appendChatMessage(msg) {
    if (!els.chatMessages) return;
    if (els.chatWelcome) {
      els.chatWelcome.hidden = true;
    }

    const isUser = msg.role === "user";
    const wrapper = createEl("div", `chat-msg ${isUser ? "chat-msg-user" : "chat-msg-assistant"}`);
    const bubble = createEl("div", "chat-bubble");
    if (isUser) {
      bubble.textContent = msg.content;
    } else {
      renderFormattedBubbleText(bubble, msg.content);
    }
    wrapper.appendChild(bubble);

    if (!isUser) {
      const footer = createEl("div", "chat-msg-footer");
      const badges = createEl("div", "chat-msg-badges");
      const isOllama = msg.engine === "ollama";
      const engineText = isOllama
        ? `Ollama \u00b7 ${msg.model || "local"}`
        : "Deterministic";
      badges.appendChild(
        createEl("span", isOllama ? "chat-badge chat-badge-emerald" : "chat-badge", engineText)
      );
      if (msg.grounded) {
        badges.appendChild(createEl("span", "chat-badge chat-badge-emerald", "Verified"));
      }
      if (msg.fallback_reason) {
        const reasonLabel =
          msg.fallback_reason === "ungrounded_number"
            ? "Auto-corrected (exact ledger)"
            : "Local fallback";
        badges.appendChild(createEl("span", "chat-badge chat-badge-amber", reasonLabel));
      }
      footer.appendChild(badges);

      const copyBtn = createEl("button", "chat-copy-btn", "Copy");
      copyBtn.type = "button";
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(msg.content || "");
          showToast("Copied response.", "emerald");
        } catch (_err) {
          showToast("Unable to copy to clipboard.", "amber");
        }
      });
      footer.appendChild(copyBtn);
      wrapper.appendChild(footer);

      const facts = Array.isArray(msg.facts_used) ? msg.facts_used : [];
      if (facts.length > 0) {
        const details = document.createElement("details");
        details.className = "chat-sources";
        const summary = createEl("summary", "", `Verified sources (${facts.length})`);
        const list = createEl("ul", "chat-sources-list");
        for (const fact of facts) {
          list.appendChild(createEl("li", "", String(fact)));
        }
        details.appendChild(summary);
        details.appendChild(list);
        wrapper.appendChild(details);
      }
    }

    els.chatMessages.appendChild(wrapper);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
  }

  function appendTypingIndicator() {
    if (!els.chatMessages) return null;
    const wrapper = createEl("div", "chat-msg chat-msg-assistant");
    const bubble = createEl("div", "chat-bubble chat-typing");
    bubble.setAttribute("aria-label", "Paydar is thinking");
    bubble.appendChild(document.createElement("span"));
    bubble.appendChild(document.createElement("span"));
    bubble.appendChild(document.createElement("span"));
    wrapper.appendChild(bubble);
    els.chatMessages.appendChild(wrapper);
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
    return wrapper;
  }

  function autoResizeChatInput() {
    if (!els.chatInput) return;
    els.chatInput.style.height = "auto";
    els.chatInput.style.height = `${Math.min(120, els.chatInput.scrollHeight)}px`;
  }

  async function sendChatQuestion(rawQuestion) {
    const question = String(rawQuestion || "").trim();
    if (!question || state.chatBusy) return;

    const priorHistory = state.chatMessages.slice(-6).map((m) => ({
      role: m.role,
      content: m.content,
    }));

    const selected =
      (els.chatModelSelect && els.chatModelSelect.value) ||
      state.chatSelectedModel ||
      "deterministic";
    const useOllama = selected.startsWith("ollama:");
    const selectedModel = useOllama ? selected.slice("ollama:".length) : null;

    const userMsg = { role: "user", content: question };
    state.chatMessages.push(userMsg);
    appendChatMessage(userMsg);

    if (els.chatInput) {
      els.chatInput.value = "";
      autoResizeChatInput();
    }

    state.chatBusy = true;
    if (els.btnChatSend) els.btnChatSend.disabled = true;
    const typingEl = appendTypingIndicator();

    try {
      const payload = {
        question,
        use_ollama: useOllama,
        history: priorHistory,
      };
      if (selectedModel) {
        payload.model = selectedModel;
      }
      const res = await apiFetch("/api/advisor/ask", {
        method: "POST",
        body: payload,
      });
      if (typingEl) typingEl.remove();

      const assistantMsg = {
        role: "assistant",
        content: res.answer || "",
        engine: res.engine || "deterministic",
        model: res.model || null,
        grounded: Boolean(res.grounded),
        fallback_reason: res.fallback_reason || null,
        facts_used: Array.isArray(res.facts_used) ? res.facts_used : [],
      };
      state.chatMessages.push(assistantMsg);
      appendChatMessage(assistantMsg);
    } catch (err) {
      if (typingEl) typingEl.remove();
      showToast(err.message || "Failed to answer question.", "rose");
    } finally {
      state.chatBusy = false;
      if (els.btnChatSend) els.btnChatSend.disabled = false;
      if (els.chatInput && state.chatOpen) els.chatInput.focus();
    }
  }

  async function handleChatSubmit(event) {
    event.preventDefault();
    if (!els.chatInput) return;
    const question = els.chatInput.value.trim();
    if (!question) {
      els.chatInput.focus();
      return;
    }
    await sendChatQuestion(question);
  }

  async function handleBudgetUpsert(event) {
    event.preventDefault();
    const categoryId = (els.budgetCategorySelect.value || "").trim();
    const rawDollars = Number(els.budgetLimitDollars.value);
    if (!categoryId) {
      showToast("Select a category for this budget.", "amber");
      els.budgetCategorySelect.focus();
      return;
    }
    if (!Number.isFinite(rawDollars) || rawDollars <= 0) {
      showToast("Enter a positive dollar limit.", "amber");
      els.budgetLimitDollars.focus();
      return;
    }
    const limitCents = Math.round(rawDollars * 100);
    if (limitCents <= 0) {
      showToast("Enter a positive dollar limit.", "amber");
      return;
    }

    els.btnBudgetSave.disabled = true;
    els.btnBudgetSave.textContent = "Saving\u2026";
    try {
      await apiFetch("/api/budgets", {
        method: "POST",
        body: {
          category_id: categoryId,
          limit_cents: limitCents,
          period_kind: "month",
        },
      });
      const periodParam = encodeURIComponent(state.activePeriod || "30d");
      state.advisorBudgets = await apiFetch(`/api/budgets?period=${periodParam}`);
      renderAdvisorBudgets();
      els.budgetLimitDollars.value = "";
      showToast(
        `Saved ${formatCategoryLabel(categoryId)} budget (${formatCents(limitCents)}/mo).`,
        "emerald"
      );
    } catch (err) {
      showToast(err.message || "Could not save budget.", "rose");
    } finally {
      els.btnBudgetSave.disabled = false;
      els.btnBudgetSave.textContent = "Save Budget";
    }
  }

  async function handleCreateBackup() {
    if (state.creatingBackup || !els.btnCreateBackup) return;
    state.creatingBackup = true;
    els.btnCreateBackup.disabled = true;
    els.btnCreateBackup.textContent = "Creating Backup\u2026";
    try {
      const res = await apiFetch("/api/ops/backup", { method: "POST" });
      const fullPath = String((res && res.backup_dir) || "");
      const folderName = fullPath.split(/[\\/]/).filter(Boolean).pop() || fullPath || "backup";
      showToast(`Encrypted backup created: ${folderName}`, "emerald");
    } catch (err) {
      showToast(err.message || "Backup creation failed.", "rose");
    } finally {
      state.creatingBackup = false;
      els.btnCreateBackup.disabled = false;
      els.btnCreateBackup.textContent = "Create Encrypted Backup";
    }
  }

  async function handleAdvisorPreview(event) {
    event.preventDefault();
    const question = (els.advisorQuestion.value || "").trim();
    const mode = els.advisorCoarsenMode.value || "bucket_100_usd";
    const blocklistTerms = (els.advisorBlocklist.value || "")
      .split(",")
      .map((t) => t.trim())
      .filter((t) => t.length > 0);

    els.btnAdvisorPreview.disabled = true;
    els.btnAdvisorPreview.textContent = "Checking Privacy Firewall\u2026";
    els.btnAdvisorApprove.disabled = true;

    try {
      const result = await apiFetch("/api/advisor/preview", {
        method: "POST",
        body: {
          question,
          mode,
          blocklist_terms: blocklistTerms,
        },
      });
      state.advisorPreview = result;
      els.advisorPreviewResult.hidden = false;

      if (result.passed) {
        els.advisorLeakBadge.className = "pill pill-emerald";
        els.advisorLeakBadge.textContent = "LeakVerifier Passed";
        els.btnAdvisorApprove.disabled = false;
      } else {
        els.advisorLeakBadge.className = "pill pill-rose";
        els.advisorLeakBadge.textContent = "Blocked by Privacy Firewall";
        els.btnAdvisorApprove.disabled = true;
      }

      els.advisorPayloadSha.textContent = `SHA-256: ${result.payload_sha256 || ""}`;

      clearNode(els.advisorViolationsList);
      const violations = Array.isArray(result.violations) ? result.violations : [];
      if (violations.length > 0) {
        els.advisorViolationsList.hidden = false;
        for (const v of violations) {
          els.advisorViolationsList.appendChild(
            createEl("div", "alert alert-rose", `[${v.rule}] ${v.detail}`)
          );
        }
      } else {
        els.advisorViolationsList.hidden = true;
      }

      els.advisorPayloadJson.textContent = JSON.stringify(result.payload || {}, null, 2);
    } catch (err) {
      showToast(err.message || "Failed to generate advisor preview", "rose");
    } finally {
      els.btnAdvisorPreview.disabled = false;
      els.btnAdvisorPreview.textContent = "Preview Anonymized Payload";
    }
  }

  async function handleAdvisorApprove() {
    const preview = state.advisorPreview;
    if (!preview || !preview.passed || !preview.payload_sha256) return;

    els.btnAdvisorApprove.disabled = true;
    els.btnAdvisorApprove.textContent = "Recording Approval\u2026";
    try {
      const res = await apiFetch("/api/advisor/approve", {
        method: "POST",
        body: { payload_sha256: preview.payload_sha256 },
      });
      const shortSha = String(res.payload_sha256 || "").slice(0, 12);
      showToast(`Outbound payload approved and audit-logged (${shortSha}\u2026).`, "emerald");
    } catch (err) {
      showToast(err.message || "Approval failed", "rose");
      els.btnAdvisorApprove.disabled = false;
    } finally {
      els.btnAdvisorApprove.textContent = "Approve Outbound Payload";
    }
  }

  function readFileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const raw = String(reader.result || "");
        const commaIdx = raw.indexOf(",");
        resolve(commaIdx >= 0 ? raw.slice(commaIdx + 1) : raw);
      };
      reader.onerror = () => reject(new Error("Could not read selected file."));
      reader.readAsDataURL(file);
    });
  }

  async function handleStatementUpload() {
    if (state.uploading) return;
    const files = els.inputUploadStatement.files;
    if (!files || files.length === 0) return;

    const file = files[0];
    state.uploading = true;
    els.labelUploadStatement.textContent = "Uploading\u2026";
    try {
      const contentB64 = await readFileAsBase64(file);
      const result = await apiFetch("/api/inbox/upload", {
        method: "POST",
        body: {
          filename: file.name,
          content_b64: contentB64,
        },
      });
      if (state.status) {
        state.status.inbox_count = result.inbox_count;
        renderStatusMeta();
      } else {
        await refreshStatus();
      }
      showToast(`Uploaded "${result.saved_name}" to Inbox (${result.inbox_count} pending).`, "emerald");
    } catch (err) {
      showToast(err.message || "Statement upload failed", "rose");
    } finally {
      state.uploading = false;
      els.inputUploadStatement.value = "";
      els.labelUploadStatement.textContent = "Upload PDF / CSV / OFX";
    }
  }

  /* --------------------------------------------------------------------------
   * Inbox Scanning
   * ------------------------------------------------------------------------ */

  // /inbox/scan returns {files_processed, rows_inserted, outcomes[{status, ...}]}; derive counts here.
  function summarizeScan(result) {
    const outcomes = result && Array.isArray(result.outcomes) ? result.outcomes : [];
    const count = (pred) => outcomes.filter((o) => o && pred(String(o.status || ""))).length;
    const imported = count((s) => s === "imported");
    const holderReview = count((s) => s === "holder_review");
    const pending = count((s) => s === "pending");
    return {
      processed: Number(result && result.files_processed) || outcomes.length,
      rows: Number(result && result.rows_inserted) || 0,
      imported,
      holderReview,
      attention: outcomes.length - imported - holderReview - pending,
    };
  }

  function renderScanResults(result) {
    els.scanResultsBox.hidden = false;
    const summary = summarizeScan(result);
    clearNode(els.scanSummaryPills);
    clearNode(els.scanOutcomesList);

    els.scanSummaryPills.appendChild(
      createEl("span", "pill", `Processed: ${summary.processed}`)
    );
    els.scanSummaryPills.appendChild(
      createEl("span", "pill pill-emerald", `Imported: ${summary.imported}`)
    );
    const attn = summary.attention;
    els.scanSummaryPills.appendChild(
      createEl("span", attn > 0 ? "pill pill-amber" : "pill pill-muted", `Needs Attention: ${attn}`)
    );

    const outcomes = Array.isArray(result.outcomes) ? result.outcomes : [];
    if (outcomes.length === 0) {
      els.scanOutcomesList.appendChild(
        createEl("li", "scan-outcome-item text-muted", "No new files found in Inbox/.")
      );
      return;
    }

    for (const item of outcomes) {
      const li = createEl("li", "scan-outcome-item");
      const name =
        (typeof item === "string" && item) ||
        item.filename ||
        item.file ||
        item.path ||
        item.statement_id ||
        "Inbox item";
      li.appendChild(createEl("span", "scan-outcome-name", name));

      const statusText =
        (typeof item === "object" && (item.status || item.outcome || item.reason || item.message)) ||
        "processed";
      const lower = String(statusText).toLowerCase();
      let pillClass = "pill";
      if (lower.includes("import") || lower.includes("ok") || lower.includes("reconcil")) {
        pillClass = "pill pill-emerald";
      } else if (lower.includes("error") || lower.includes("fail") || lower.includes("mismatch")) {
        pillClass = "pill pill-rose";
      } else if (lower.includes("attention") || lower.includes("skip") || lower.includes("dup")) {
        pillClass = "pill pill-amber";
      }
      li.appendChild(createEl("span", pillClass, String(statusText)));
      els.scanOutcomesList.appendChild(li);
    }
  }

  async function runInboxScan(mode) {
    if (state.scanning) return;
    state.scanning = true;
    state.lastScanMode = mode;
    els.btnQuickScan.disabled = true;
    els.btnScanRetain.disabled = true;
    els.btnScanAbsorb.disabled = true;
    els.btnQuickScan.textContent = "Scanning\u2026";

    try {
      const result = await apiFetch("/api/inbox/scan", {
        method: "POST",
        body: { mode, auto_create_accounts: true },
      });

      renderScanResults(result);
      await loadUnlockedData();

      const summary = summarizeScan(result);
      const imported = summary.imported;
      const attn = summary.attention;
      const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
      if (summary.holderReview > 0) {
        showToast(
          `${plural(summary.holderReview, "statement")} waiting in Review Queue: confirm who the account holder is.`,
          "amber"
        );
      }
      const dc = result && result.data_check;
      if (dc && dc.status !== "green") {
        showToast(
          dc.status === "red"
            ? "Data Check found numbers that are wrong until fixed. See Data Check on the dashboard."
            : "Data Check: something is missing or unverified. See Data Check on the dashboard.",
          dc.status === "red" ? "rose" : "amber"
        );
      }
      if (imported > 0) {
        showToast(
          `Scan complete (${mode}): imported ${plural(imported, "file")} (${plural(summary.rows, "transaction")})${attn > 0 ? `, ${attn} need attention` : ""}.`,
          attn > 0 ? "amber" : "emerald"
        );
      } else if (summary.holderReview > 0) {
        // Already reported above.
      } else if (attn > 0) {
        showToast(`Scan complete (${mode}): ${attn} file${attn === 1 ? "" : "s"} moved to Needs Attention.`, "amber");
      } else {
        showToast(`Inbox scanned (${mode}): no new files to import.`);
      }
    } catch (err) {
      showToast(err.message || "Inbox scan failed", "rose");
    } finally {
      state.scanning = false;
      els.btnQuickScan.disabled = false;
      els.btnScanRetain.disabled = false;
      els.btnScanAbsorb.disabled = false;
      els.btnQuickScan.textContent = "Scan Inbox";
    }
  }

  /* --------------------------------------------------------------------------
   * Auth Flows: Init, Unlock, Lock
   * ------------------------------------------------------------------------ */

  // Must match InitBody.passphrase min_length in api/http.py.
  const MIN_INIT_PASSPHRASE_LENGTH = 12;

  async function handleInitSubmit(event) {
    event.preventDefault();
    showAlert(els.initError, "");

    const passphrase = els.initPassphrase.value;
    const confirm = els.initPassphraseConfirm.value;

    if (!passphrase) {
      showAlert(els.initError, "Enter a master passphrase.");
      return;
    }
    if (passphrase.length < MIN_INIT_PASSPHRASE_LENGTH) {
      showAlert(
        els.initError,
        `Use at least ${MIN_INIT_PASSPHRASE_LENGTH} characters. A longer passphrase is much harder to guess.`,
      );
      return;
    }
    if (passphrase !== confirm) {
      showAlert(els.initError, "Passphrases do not match.");
      return;
    }

    els.btnInitSubmit.disabled = true;
    els.btnInitSubmit.textContent = "Initializing Vault\u2026";

    try {
      const result = await apiFetch("/api/init", {
        method: "POST",
        body: { passphrase },
      });

      els.initPassphrase.value = "";
      els.initPassphraseConfirm.value = "";
      els.recoveryKeyValue.textContent = result.recovery_key || "";
      els.initFormPanel.hidden = true;
      els.initRecoveryPanel.hidden = false;
    } catch (err) {
      showAlert(els.initError, err.message || "Could not initialize vault.");
    } finally {
      els.btnInitSubmit.disabled = false;
      els.btnInitSubmit.textContent = "Create Encrypted Vault";
    }
  }

  async function handleUnlockSubmit(event) {
    event.preventDefault();
    showAlert(els.unlockError, "");

    const passphrase = els.unlockPassphrase.value;
    if (!passphrase) {
      showAlert(els.unlockError, "Enter your passphrase.");
      return;
    }

    els.btnUnlockSubmit.disabled = true;
    els.btnUnlockSubmit.textContent = "Decrypting\u2026";

    try {
      const result = await apiFetch("/api/unlock", {
        method: "POST",
        body: { passphrase },
      });
      els.unlockPassphrase.value = "";
      state.unlockMeta = {
        chain_ok: result.chain_ok,
        failures_before: result.failures_before,
      };
      await loadUnlockedData();
      setActiveScreen("main");
      setActiveTab("cockpit");
    } catch (err) {
      const prefix = err.status === 429 ? "Too many attempts: " : "";
      showAlert(els.unlockError, `${prefix}${err.message || "Incorrect passphrase."}`);
      els.unlockPassphrase.select();
    } finally {
      els.btnUnlockSubmit.disabled = false;
      els.btnUnlockSubmit.textContent = "Unlock Vault";
    }
  }

  async function handleLockVault() {
    try {
      await apiFetch("/api/lock", { method: "POST" });
    } catch (_err) {
      // Proceed to lock UI regardless
    }

    state.dashboard = null;
    state.review = null;
    state.transactions = null;
    state.advisorHealth = null;
    state.advisorOllamaStatus = null;
    state.advisorNetWorth = null;
    state.advisorManualBalances = null;
    state.advisorPayroll = null;
    state.advisorDebtPlan = null;
    state.advisorSubscriptions = null;
    state.advisorBudgets = null;
    state.advisorPreview = null;
    state.unlockMeta = null;
    state.categoryMap.clear();
    clearNode(els.categoryChart);
    clearNode(els.recentTxBody);
    clearNode(els.reviewList);
    if (els.txTableBody) clearNode(els.txTableBody);
    if (els.txSummaryLine) els.txSummaryLine.textContent = "0 transactions \u00b7 Net $0.00";
    clearNode(els.accountsTableBody);
    clearNode(els.statementsTableBody);
    clearNode(els.advisorAllocation);
    clearNode(els.advisorRecsList);
    clearNode(els.advisorTopicsList);
    clearNode(els.advisorViolationsList);
    if (els.advisorManualList) clearNode(els.advisorManualList);
    if (els.advisorPayrollSummary) els.advisorPayrollSummary.hidden = true;
    if (els.advisorDebtResult) els.advisorDebtResult.hidden = true;
    if (els.advisorDebtEmpty) els.advisorDebtEmpty.hidden = false;
    if (els.advisorSubsList) clearNode(els.advisorSubsList);
    if (els.advisorBudgetsList) clearNode(els.advisorBudgetsList);
    clearChatHistory();
    closeChatDrawer();
    resetWave18State();
    if (els.advisorOllamaBadge) {
      els.advisorOllamaBadge.className = "pill pill-muted";
      els.advisorOllamaBadge.textContent = "Offline Deterministic";
    }
    if (els.advisorNwAssets) els.advisorNwAssets.textContent = "\u2014";
    if (els.advisorNwLiabilities) els.advisorNwLiabilities.textContent = "\u2014";
    if (els.advisorNwTotal) els.advisorNwTotal.textContent = "\u2014";
    els.advisorPreviewResult.hidden = true;
    els.advisorPayloadJson.textContent = "";
    els.btnAdvisorApprove.disabled = true;
    els.heroSafeAmount.textContent = "\u2014";
    els.heroLiquid.textContent = "\u2014";
    els.heroBills.textContent = "\u2014";
    els.kpiIncome.textContent = "\u2014";
    els.kpiSpend.textContent = "\u2014";
    els.scanResultsBox.hidden = true;

    await refreshStatus().catch(() => {});
    setActiveScreen("unlock");
    showToast("Vault locked.");
  }

  async function handleAddAccount(event) {
    event.preventDefault();
    showAlert(els.accError, "");

    const displayLabel = els.accLabel.value.trim();
    const institutionKey = els.accInstitution.value.trim();
    const accountType = els.accType.value;
    const rawLast4 = els.accLast4.value.trim();

    if (!displayLabel || !institutionKey) {
      showAlert(els.accError, "Display label and institution key are required.");
      return;
    }
    if (rawLast4 && !/^\d{4}$/.test(rawLast4)) {
      showAlert(els.accError, "Last 4 must be exactly 4 digits.");
      return;
    }

    els.btnAddAccount.disabled = true;
    els.btnAddAccount.textContent = "Adding\u2026";

    try {
      await apiFetch("/api/accounts", {
        method: "POST",
        body: {
          display_label: displayLabel,
          institution_key: institutionKey,
          account_type: accountType,
          last4: rawLast4 || null,
        },
      });

      els.formAddAccount.reset();
      await loadUnlockedData();
      showToast(`Account "${displayLabel}" added.`, "emerald");
    } catch (err) {
      showAlert(els.accError, err.message || "Could not create account.");
    } finally {
      els.btnAddAccount.disabled = false;
      els.btnAddAccount.textContent = "Add Account";
    }
  }

  /* --------------------------------------------------------------------------
   * Keyboard Shortcuts
   * ------------------------------------------------------------------------ */

  function isEditableTarget(target) {
    if (!target) return false;
    const tag = target.tagName;
    return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
  }

  function handleKeyDown(event) {
    if (els.screenMain.hidden) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;

    const key = event.key;

    // Global Privacy Blur toggle with 'P'
    if ((key === "p" || key === "P") && !isEditableTarget(event.target)) {
      event.preventDefault();
      setPrivacyBlur(!state.privacyBlur);
      return;
    }

    // Review Queue shortcuts (never hijack holder-review cards or focused buttons)
    const inHolderCards =
      event.target && event.target.closest && event.target.closest("#holder-review-section");
    const onButton = event.target && event.target.tagName === "BUTTON";
    if (key === "Enter" && onButton) return;
    if (state.activeTab === "review" && !inHolderCards && !isEditableTarget(event.target)) {
      const cards = Array.from(els.reviewList.querySelectorAll(".review-card"));
      if (cards.length === 0) return;

      if (key === "j" || key === "J" || key === "ArrowDown") {
        event.preventDefault();
        selectReviewCard(state.selectedReviewIndex + 1);
      } else if (key === "k" || key === "K" || key === "ArrowUp") {
        event.preventDefault();
        selectReviewCard(state.selectedReviewIndex - 1);
      } else if (key === "r" || key === "R") {
        event.preventDefault();
        const card = cards[state.selectedReviewIndex];
        const cb = card && card.querySelector('input[type="checkbox"]');
        if (cb) cb.checked = !cb.checked;
      } else if (key === "Enter") {
        event.preventDefault();
        const card = cards[state.selectedReviewIndex];
        const saveBtn = card && card.querySelector("button.btn-primary");
        if (saveBtn && !saveBtn.disabled) saveBtn.click();
      }
    }
  }

  /* --------------------------------------------------------------------------
   * Wave 1.8: Shared helpers (money input, months, view states)
   * ------------------------------------------------------------------------ */

  const PERSON_RELATIONSHIPS = [
    "self",
    "spouse",
    "partner",
    "child",
    "parent",
    "sibling",
    "dependent",
    "business",
    "other",
  ];
  const GOAL_KIND_LABELS = {
    savings: "Savings",
    sinking_fund: "Sinking Fund",
    debt_payoff: "Debt Payoff",
  };
  const NEW_PERSON_VALUE = "__new__";
  let uidCounter = 0;

  function nextUid(prefix) {
    uidCounter += 1;
    return `${prefix}-${uidCounter}`;
  }

  // Parse "$1,234.5" style dollar text into integer cents; null when invalid.
  function parseDollarsToCents(raw) {
    const cleaned = String(raw === undefined || raw === null ? "" : raw).replace(/[$,\s]/g, "");
    if (!/^\d+(\.\d{0,2})?$/.test(cleaned)) return null;
    const parts = cleaned.split(".");
    const whole = Number(parts[0]);
    const frac = Number(((parts[1] || "") + "00").slice(0, 2));
    if (!Number.isSafeInteger(whole)) return null;
    return whole * 100 + frac;
  }

  function centsToInputValue(cents) {
    const n = Math.abs(Math.trunc(Number(cents) || 0));
    return `${Math.floor(n / 100)}.${String(n % 100).padStart(2, "0")}`;
  }

  // The month of the newest imported data, so Budgets opens where the numbers are.
  function latestDataMonthKey() {
    const asOf = String((state.dashboard && state.dashboard.as_of) || "");
    const now = currentMonthKey();
    return /^\d{4}-\d{2}/.test(asOf) && asOf.slice(0, 7) < now ? asOf.slice(0, 7) : now;
  }

  function currentMonthKey() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
  }

  function shiftMonthKey(key, delta) {
    const match = /^(\d{4})-(\d{2})$/.exec(String(key || ""));
    if (!match) return currentMonthKey();
    const total = Number(match[1]) * 12 + (Number(match[2]) - 1) + delta;
    const year = Math.floor(total / 12);
    const month = (total % 12) + 1;
    return `${year}-${String(month).padStart(2, "0")}`;
  }

  function formatMonthLong(key) {
    const match = /^(\d{4})-(\d{2})$/.exec(String(key || ""));
    if (!match) return String(key || "—");
    const d = new Date(Number(match[1]), Number(match[2]) - 1, 1);
    return d.toLocaleDateString("en-US", { month: "long", year: "numeric" });
  }

  function formatShortDate(iso, withYear) {
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso || ""));
    if (!match) return String(iso || "—");
    const d = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
    const opts = { month: "short", day: "numeric" };
    if (withYear) opts.year = "numeric";
    return d.toLocaleDateString("en-US", opts);
  }

  function makeButton(label, className, onClick, ariaLabel) {
    const btn = createEl("button", className, label);
    btn.type = "button";
    if (ariaLabel) btn.setAttribute("aria-label", ariaLabel);
    if (onClick) btn.addEventListener("click", onClick);
    return btn;
  }

  function makeMoneyInput(valueCents, ariaLabel) {
    const input = document.createElement("input");
    input.type = "text";
    input.inputMode = "decimal";
    input.autocomplete = "off";
    input.className = "money-input";
    input.placeholder = "0.00";
    if (valueCents !== undefined && valueCents !== null) {
      input.value = centsToInputValue(valueCents);
    }
    if (ariaLabel) input.setAttribute("aria-label", ariaLabel);
    return input;
  }

  // Render a loading / empty / error state into a dedicated status container.
  function renderViewStatus(container, kind, message, onRetry) {
    if (!container) return;
    clearNode(container);
    container.removeAttribute("role");
    if (!kind) {
      container.hidden = true;
      container.className = "view-status";
      return;
    }
    container.hidden = false;
    container.className = `view-status view-status-${kind}`;
    if (kind === "loading") {
      container.setAttribute("role", "status");
      container.appendChild(createEl("span", "spinner", ""));
      container.appendChild(createEl("span", "", message || "Loading…"));
    } else if (kind === "error") {
      container.setAttribute("role", "alert");
      container.appendChild(createEl("span", "", message || "Something went wrong."));
      if (onRetry) {
        container.appendChild(makeButton("Retry", "btn btn-ghost btn-sm", onRetry));
      }
    } else {
      container.appendChild(createEl("span", "", message || "Nothing here yet."));
    }
  }

  function getAllCategories() {
    return (state.review && Array.isArray(state.review.categories) && state.review.categories) || [];
  }

  function getKnownAccounts() {
    return (state.dashboard && Array.isArray(state.dashboard.accounts) && state.dashboard.accounts) || [];
  }

  function severityPillClass(severity) {
    const s = String(severity || "").toLowerCase();
    if (s === "critical" || s === "high" || s === "error" || s === "danger") return "pill pill-rose";
    if (s === "warn" || s === "warning" || s === "medium") return "pill pill-amber";
    return "pill pill-muted";
  }

  /* --------------------------------------------------------------------------
   * Alerts Bell
   * ------------------------------------------------------------------------ */

  async function loadAlerts() {
    try {
      const data = await apiFetch("/api/alerts");
      state.alerts.items = data && Array.isArray(data.items) ? data.items : [];
      state.alerts.error = null;
    } catch (err) {
      state.alerts.error = err.message || "Could not load alerts.";
    }
    renderAlerts();
  }

  function renderAlerts() {
    const items = state.alerts.items;
    const count = items.length;
    els.alertsCount.hidden = count === 0;
    els.alertsCount.textContent = count > 99 ? "99+" : String(count);
    els.btnAlerts.setAttribute(
      "aria-label",
      count === 0 ? "Alerts, none unread" : `Alerts, ${count} unread`
    );
    els.btnAlertsReadAll.hidden = count < 2;

    clearNode(els.alertsList);
    if (state.alerts.error) {
      const box = createEl("div", "view-status view-status-error");
      box.setAttribute("role", "alert");
      box.appendChild(createEl("span", "", state.alerts.error));
      box.appendChild(makeButton("Retry", "btn btn-ghost btn-sm", loadAlerts));
      els.alertsList.appendChild(box);
      return;
    }
    if (count === 0) {
      els.alertsList.appendChild(createEl("p", "alerts-empty", "You're all caught up."));
      return;
    }
    for (const alert of items) {
      const row = createEl("div", "alert-item");
      const head = createEl("div", "alert-item-head");
      head.appendChild(
        createEl("span", severityPillClass(alert.severity), formatAccountType(alert.kind))
      );
      head.appendChild(createEl("span", "mono-subtle", formatShortDate(alert.created_at, true)));
      row.appendChild(head);
      row.appendChild(createEl("p", "alert-item-msg", alert.message || "Alert"));
      const actions = createEl("div", "alert-item-actions");
      actions.appendChild(
        makeButton("Mark read", "btn btn-ghost btn-sm", () => resolveAlert(alert.alert_id, "read"))
      );
      actions.appendChild(
        makeButton("Dismiss", "btn btn-outline-danger btn-sm", () =>
          resolveAlert(alert.alert_id, "dismiss")
        )
      );
      row.appendChild(actions);
      els.alertsList.appendChild(row);
    }
  }

  async function resolveAlert(alertId, action) {
    try {
      await apiFetch(`/api/alerts/${encodeURIComponent(alertId)}/${action}`, { method: "POST" });
    } catch (err) {
      if (err.status !== 404) {
        showToast(err.message || "Could not update alert.", "rose");
        return;
      }
    }
    state.alerts.items = state.alerts.items.filter((a) => a.alert_id !== alertId);
    renderAlerts();
    const first = els.alertsList.querySelector("button");
    (first || els.btnAlerts).focus();
  }

  async function markAllAlertsRead() {
    const ids = state.alerts.items.map((a) => a.alert_id);
    await Promise.all(
      ids.map((id) =>
        apiFetch(`/api/alerts/${encodeURIComponent(id)}/read`, { method: "POST" }).catch(() => null)
      )
    );
    await loadAlerts();
    els.btnAlerts.focus();
  }

  function setAlertsOpen(open) {
    state.alerts.open = Boolean(open);
    els.alertsPanel.hidden = !state.alerts.open;
    els.btnAlerts.setAttribute("aria-expanded", String(state.alerts.open));
    if (state.alerts.open) {
      loadAlerts().then(() => {
        const first = els.alertsPanel.querySelector("button:not([hidden])");
        if (first && state.alerts.open) first.focus();
      });
    }
  }

  /* --------------------------------------------------------------------------
   * Cash Forecast Strip
   * ------------------------------------------------------------------------ */

  async function loadForecast() {
    renderViewStatus(els.forecastStatus, "loading", "Projecting balances…");
    els.forecastBody.hidden = true;
    try {
      state.forecast.data = await apiFetch(`/api/forecast?days=${state.forecast.days}`);
      state.forecast.error = null;
    } catch (err) {
      state.forecast.data = null;
      state.forecast.error = err.message || "Could not load the forecast.";
    }
    renderForecast();
  }

  function renderForecast() {
    for (const btn of els.forecastToggle) {
      const active = Number(btn.dataset.forecastDays) === state.forecast.days;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    if (state.forecast.error) {
      els.forecastBody.hidden = true;
      renderViewStatus(els.forecastStatus, "error", state.forecast.error, loadForecast);
      return;
    }
    const data = state.forecast.data;
    if (!data) {
      els.forecastBody.hidden = true;
      renderViewStatus(els.forecastStatus, "empty", "No forecast yet. Import statements to project your balance.");
      return;
    }
    renderViewStatus(els.forecastStatus, null);
    els.forecastBody.hidden = false;

    const minCents = Number(data.min_balance_cents);
    els.forecastMin.textContent = formatCents(minCents);
    els.forecastMin.classList.toggle("text-rose", minCents < 0);
    els.forecastSubtitle.textContent = `Next ${data.days} days from ${formatShortDate(data.as_of, true)} · starting at ${formatCents(data.start_balance_cents)}`;
    const notes = data.start_balance_notes || [];
    if (notes.length) {
      els.forecastSubtitle.textContent += ` · starting balance may be off: ${notes.join("; ")}`;
    }
    els.forecastSubtitle.classList.add("money");

    if (data.first_below_threshold) {
      els.forecastBelow.textContent = formatShortDate(data.first_below_threshold, true);
      els.forecastBelow.className = "forecast-figure text-rose";
    } else {
      els.forecastBelow.textContent = `None in ${data.days} days`;
      els.forecastBelow.className = "forecast-figure text-emerald";
    }
    els.forecastThreshold.textContent = `Threshold ${formatCents(data.low_balance_threshold_cents)}`;

    clearNode(els.forecastEvents);
    const asOf = String(data.as_of || "");
    const events = (Array.isArray(data.events) ? data.events : [])
      .filter((e) => String(e.date) >= asOf)
      .slice()
      .sort((a, b) => String(a.date).localeCompare(String(b.date)))
      .slice(0, 5);
    if (events.length === 0) {
      els.forecastEvents.appendChild(
        createEl("li", "forecast-event-empty", "No recurring bills or paydays detected yet.")
      );
      return;
    }
    for (const ev of events) {
      const li = createEl("li", "forecast-event");
      li.appendChild(createEl("span", "mono-subtle forecast-event-date", formatShortDate(ev.date)));
      const label = createEl("span", "forecast-event-label", ev.label || formatAccountType(ev.kind));
      li.appendChild(label);
      const amt = Number(ev.amount_cents);
      li.appendChild(
        createEl(
          "span",
          amt > 0 ? "money text-emerald forecast-event-amt" : "money forecast-event-amt",
          formatCents(amt, { showPlus: amt > 0 })
        )
      );
      els.forecastEvents.appendChild(li);
    }
  }

  /* --------------------------------------------------------------------------
   * Account Review ("Which account is this?")
   * ------------------------------------------------------------------------ */

  const NEW_ACCOUNT_VALUE = "__new_account__";
  const ACCOUNT_TYPE_CHOICES = ["checking", "savings", "credit_card", "loan", "mortgage", "cash", "brokerage_cash", "brokerage", "retirement"];

  async function loadAccountReview() {
    const epoch = state.lockEpoch;
    state.accountReview.loading = true;
    if (state.accountReview.items.length === 0) {
      renderViewStatus(els.accountReviewStatus, "loading", "Checking statements awaiting an account…");
    }
    let next;
    try {
      const data = await apiFetch("/api/inbox/awaiting");
      next = {
        items: data && Array.isArray(data.items) ? data.items : [],
        accounts: data && Array.isArray(data.accounts) ? data.accounts : [],
        error: null,
      };
    } catch (err) {
      next = { items: [], accounts: [], error: err.message || "Could not load statements awaiting an account." };
    }
    if (epoch !== state.lockEpoch) return; // locked meanwhile: drop the late answer
    state.accountReview = { ...next, loading: false };
    renderAccountReview();
  }

  function renderAccountReview() {
    const items = state.accountReview.items;
    const hasError = Boolean(state.accountReview.error);
    els.accountReviewSection.hidden = items.length === 0 && !hasError;
    clearNode(els.accountReviewList);
    if (hasError) {
      renderViewStatus(els.accountReviewStatus, "error", state.accountReview.error, loadAccountReview);
    } else {
      renderViewStatus(els.accountReviewStatus, null);
    }
    updateInboxZero();
    updateReviewBadge();
    for (const item of items) {
      els.accountReviewList.appendChild(buildAccountChoiceCard(item));
    }
  }

  // Keep keyboard users in place: next card's account picker, else the section or Inbox Zero.
  function focusAfterAccountAssign() {
    const next = els.accountReviewList.querySelector("select");
    const target = next || (els.reviewEmpty.hidden ? els.accountReviewSection : els.reviewEmpty);
    if (!target) return;
    if (!target.hasAttribute("tabindex") && target.tagName !== "SELECT") target.setAttribute("tabindex", "-1");
    target.focus();
  }

  function buildAccountChoiceCard(item) {
    const card = createEl("article", "card holder-card");
    const headingId = nextUid("acct-choice-title");
    card.setAttribute("aria-labelledby", headingId);

    const head = createEl("div", "review-meta-row");
    head.appendChild(createEl("span", "pill pill-amber", "Needs account"));
    head.appendChild(createEl("span", "pill", formatAccountType(item.institution_key || "unknown")));
    if (item.last4) head.appendChild(createEl("span", "mono-subtle", `••${item.last4}`));
    head.appendChild(createEl("span", "mono-subtle", `${item.period_start || "?"} → ${item.period_end || "?"}`));
    head.appendChild(createEl("span", "mono-subtle", `${Number(item.rows) || 0} transactions`));
    card.appendChild(head);

    const reason = item.type_is_guess
      ? "The statement does not say what kind of account this is."
      : "The card or account number is missing and this bank has more than one.";
    const title = createEl("h3", "review-merchant", reason);
    title.id = headingId;
    card.appendChild(title);

    const controls = createEl("div", "holder-controls");
    const selId = nextUid("acct-choice");
    const field = createEl("div", "field");
    const selLabel = createEl("label", "", "This statement belongs to");
    selLabel.htmlFor = selId;
    const select = document.createElement("select");
    select.id = selId;
    const ph = document.createElement("option");
    ph.value = "";
    ph.textContent = "Choose an account…";
    select.appendChild(ph);
    const sameBankFirst = [...state.accountReview.accounts].sort(
      (a, b) =>
        Number(b.institution_key === item.institution_key) - Number(a.institution_key === item.institution_key)
    );
    for (const acct of sameBankFirst) {
      const opt = document.createElement("option");
      opt.value = acct.account_id;
      const tail = acct.last4 ? ` ••${acct.last4}` : "";
      opt.textContent = `${acct.display_label} (${formatAccountType(acct.account_type)})${tail}`;
      select.appendChild(opt);
    }
    const newOpt = document.createElement("option");
    newOpt.value = NEW_ACCOUNT_VALUE;
    newOpt.textContent = "+ New account…";
    select.appendChild(newOpt);
    field.appendChild(selLabel);
    field.appendChild(select);
    controls.appendChild(field);

    const newFields = createEl("div", "holder-new-person");
    newFields.hidden = true;
    const nameId = nextUid("acct-new-name");
    const nameField = createEl("div", "field");
    const nameLabel = createEl("label", "", "Account name");
    nameLabel.htmlFor = nameId;
    const nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.id = nameId;
    nameInput.maxLength = 120;
    nameInput.value = `${formatAccountType(item.institution_key || "Bank")} ${formatAccountType(item.guessed_type || "checking")}`;
    nameField.appendChild(nameLabel);
    nameField.appendChild(nameInput);

    const typeId = nextUid("acct-new-type");
    const typeField = createEl("div", "field");
    const typeLabel = createEl("label", "", "Account type");
    typeLabel.htmlFor = typeId;
    const typeSelect = document.createElement("select");
    typeSelect.id = typeId;
    for (const t of ACCOUNT_TYPE_CHOICES) {
      const opt = document.createElement("option");
      opt.value = t;
      opt.textContent = formatAccountType(t);
      typeSelect.appendChild(opt);
    }
    typeSelect.value = item.guessed_type || "checking";
    typeField.appendChild(typeLabel);
    typeField.appendChild(typeSelect);
    newFields.appendChild(nameField);
    newFields.appendChild(typeField);
    controls.appendChild(newFields);
    select.addEventListener("change", () => {
      newFields.hidden = select.value !== NEW_ACCOUNT_VALUE;
      if (!newFields.hidden) nameInput.focus();
    });
    card.appendChild(controls);

    const error = createEl("div", "alert alert-rose");
    error.setAttribute("role", "alert");
    error.hidden = true;
    card.appendChild(error);

    const actions = createEl("div", "form-actions");
    const btn = makeButton("Confirm & Import", "btn btn-primary btn-sm");
    btn.addEventListener("click", async () => {
      showAlert(error, "");
      let body;
      if (!select.value) {
        showAlert(error, "Choose an account, or create a new one.");
        select.focus();
        return;
      }
      if (select.value === NEW_ACCOUNT_VALUE) {
        const label = nameInput.value.trim();
        if (!label) {
          showAlert(error, "Enter a name for the new account.");
          nameInput.focus();
          return;
        }
        body = { new_account: { display_label: label, account_type: typeSelect.value } };
      } else {
        body = { account_id: select.value };
      }
      body.inbox_mode = state.lastScanMode;
      btn.disabled = true;
      btn.textContent = "Importing…";
      try {
        const result = await apiFetch(
          `/api/inbox/awaiting/${encodeURIComponent(item.file_id)}/assign`,
          { method: "POST", body }
        );
        const inserted = Number(result && result.rows_inserted) || 0;
        if (result && result.status === "imported") {
          showToast(`Imported ${inserted} transaction${inserted === 1 ? "" : "s"}.`, "emerald");
        } else if (result && result.status === "holder_review") {
          showToast("Placed. Now confirm who this statement belongs to below.", "amber");
        } else {
          showToast("Statement was not imported. Check it in Review.", "amber");
        }
      } catch (err) {
        showAlert(error, err.message || "Could not import this statement.");
        btn.disabled = false;
        btn.textContent = "Confirm & Import";
        return;
      }
      // The import is done; a failed refresh must not read as a failed import.
      try {
        await loadUnlockedData();
      } catch (err) {
        showToast("Imported. Refresh the page to see the latest numbers.", "amber");
      }
      focusAfterAccountAssign();
    });
    actions.appendChild(btn);
    card.appendChild(actions);
    return card;
  }

  /* --------------------------------------------------------------------------
   * Holder Review ("Who is this?")
   * ------------------------------------------------------------------------ */

  async function loadHolderReview() {
    const epoch = state.lockEpoch;
    state.holderReview.loading = true;
    if (state.holderReview.items.length === 0) {
      renderViewStatus(els.holderReviewStatus, "loading", "Checking statements awaiting review…");
    }
    try {
      const [review, people] = await Promise.all([
        apiFetch("/api/holder-review"),
        apiFetch("/api/people").catch(() => ({ people: [] })),
      ]);
      state.holderReview.items = review && Array.isArray(review.items) ? review.items : [];
      state.people = people && Array.isArray(people.people) ? people.people : [];
      state.holderReview.error = null;
    } catch (err) {
      state.holderReview.items = [];
      state.holderReview.error = err.message || "Could not load statements awaiting review.";
    }
    if (epoch !== state.lockEpoch) return; // locked meanwhile: drop the late answer
    state.holderReview.loading = false;
    renderHolderReview();
  }

  // Inbox Zero only when nothing at all awaits the user and every list loaded fine.
  function updateInboxZero() {
    const txItems = state.review && Array.isArray(state.review.items) ? state.review.items : [];
    const nothingWaits =
      txItems.length === 0 &&
      state.holderReview.items.length === 0 &&
      state.accountReview.items.length === 0;
    const anyError = Boolean(state.holderReview.error || state.accountReview.error);
    const anyLoading = state.holderReview.loading || state.accountReview.loading;
    els.reviewEmpty.hidden = !(nothingWaits && !anyError && !anyLoading);
  }

  function renderHolderReview() {
    const items = state.holderReview.items;
    const hasError = Boolean(state.holderReview.error);
    els.holderReviewSection.hidden = items.length === 0 && !hasError;
    clearNode(els.holderReviewList);
    if (hasError) {
      renderViewStatus(els.holderReviewStatus, "error", state.holderReview.error, loadHolderReview);
    } else {
      renderViewStatus(els.holderReviewStatus, null);
    }
    updateInboxZero();
    updateReviewBadge();
    for (const item of items) {
      els.holderReviewList.appendChild(buildHolderCard(item));
    }
  }

  function updateReviewBadge() {
    const txCount = state.review && Array.isArray(state.review.items) ? state.review.items.length : 0;
    const total = txCount + state.holderReview.items.length + state.accountReview.items.length;
    els.navReviewBadge.hidden = total === 0;
    els.navReviewBadge.textContent = String(total);
  }

  function buildRelationshipSelect(id) {
    const select = document.createElement("select");
    select.id = id;
    for (const rel of PERSON_RELATIONSHIPS) {
      const opt = document.createElement("option");
      opt.value = rel;
      opt.textContent = formatAccountType(rel);
      select.appendChild(opt);
    }
    select.value = "other";
    return select;
  }

  function titleCaseName(name) {
    return String(name || "")
      .toLowerCase()
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  }

  function buildHolderCard(item) {
    const card = createEl("article", "card holder-card");
    const headingId = nextUid("holder-title");
    card.setAttribute("aria-labelledby", headingId);

    const head = createEl("div", "review-meta-row");
    head.appendChild(createEl("span", "pill pill-amber", "Needs holder"));
    if (item.institution_key) head.appendChild(createEl("span", "pill", formatAccountType(item.institution_key)));
    if (item.last4) head.appendChild(createEl("span", "mono-subtle", `••${item.last4}`));
    head.appendChild(
      createEl("span", "mono-subtle", `${item.period_start || "?"} → ${item.period_end || "?"}`)
    );
    card.appendChild(head);
    const title = createEl("h3", "review-merchant", item.account_label || formatAccountType(item.account_type) || "Statement");
    title.id = headingId;
    card.appendChild(title);

    const rows = [];
    const list = createEl("div", "holder-names");
    for (const detected of Array.isArray(item.detected_names) ? item.detected_names : []) {
      const row = createEl("div", "holder-name-row");
      row.appendChild(createEl("div", "holder-name", detected.name));
      if (detected.person_id) {
        const known = state.people.find((p) => p.person_id === detected.person_id);
        row.appendChild(
          createEl("span", "pill pill-emerald", `Recognized: ${known ? known.display_name : "existing person"}`)
        );
        list.appendChild(row);
        continue;
      }

      const controls = createEl("div", "holder-controls");
      const selId = nextUid("holder-map");
      const field = createEl("div", "field");
      const selLabel = createEl("label", "", "This is");
      selLabel.htmlFor = selId;
      const select = document.createElement("select");
      select.id = selId;
      const ph = document.createElement("option");
      ph.value = "";
      ph.textContent = "Choose a person…";
      select.appendChild(ph);
      for (const person of state.people) {
        const opt = document.createElement("option");
        opt.value = person.person_id;
        opt.textContent = `${person.display_name} (${formatAccountType(person.relationship)})`;
        select.appendChild(opt);
      }
      const newOpt = document.createElement("option");
      newOpt.value = NEW_PERSON_VALUE;
      newOpt.textContent = "+ New person…";
      select.appendChild(newOpt);
      field.appendChild(selLabel);
      field.appendChild(select);
      controls.appendChild(field);

      const newFields = createEl("div", "holder-new-person");
      newFields.hidden = true;
      const nameId = nextUid("holder-new-name");
      const nameField = createEl("div", "field");
      const nameLabel = createEl("label", "", "Display name");
      nameLabel.htmlFor = nameId;
      const nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.id = nameId;
      nameInput.maxLength = 120;
      nameInput.value = titleCaseName(detected.name);
      nameField.appendChild(nameLabel);
      nameField.appendChild(nameInput);

      const relId = nextUid("holder-new-rel");
      const relField = createEl("div", "field");
      const relLabel = createEl("label", "", "Relationship");
      relLabel.htmlFor = relId;
      const relSelect = buildRelationshipSelect(relId);
      relField.appendChild(relLabel);
      relField.appendChild(relSelect);

      const includeLabel = createEl("label", "checkbox-label");
      const includeBox = document.createElement("input");
      includeBox.type = "checkbox";
      includeBox.checked = true;
      includeLabel.appendChild(includeBox);
      includeLabel.appendChild(document.createTextNode("Include in my totals"));

      newFields.appendChild(nameField);
      newFields.appendChild(relField);
      newFields.appendChild(includeLabel);
      controls.appendChild(newFields);

      select.addEventListener("change", () => {
        newFields.hidden = select.value !== NEW_PERSON_VALUE;
        if (!newFields.hidden) nameInput.focus();
      });

      row.appendChild(controls);
      list.appendChild(row);
      rows.push({ name: detected.name, select, nameInput, relSelect, includeBox });
    }
    card.appendChild(list);

    const error = createEl("div", "alert alert-rose");
    error.setAttribute("role", "alert");
    error.hidden = true;
    card.appendChild(error);

    const actions = createEl("div", "form-actions");
    const resolveBtn = makeButton("Confirm & Import", "btn btn-primary btn-sm");
    resolveBtn.addEventListener("click", async () => {
      showAlert(error, "");
      const mappings = [];
      for (const r of rows) {
        if (!r.select.value) {
          showAlert(error, `Choose who “${r.name}” is.`);
          r.select.focus();
          return;
        }
        if (r.select.value === NEW_PERSON_VALUE) {
          const displayName = r.nameInput.value.trim();
          if (!displayName) {
            showAlert(error, "Enter a display name for the new person.");
            r.nameInput.focus();
            return;
          }
          mappings.push({
            name: r.name,
            new_person: {
              display_name: displayName,
              relationship: r.relSelect.value,
              include_in_totals: r.includeBox.checked,
            },
          });
        } else {
          mappings.push({ name: r.name, person_id: r.select.value });
        }
      }
      resolveBtn.disabled = true;
      resolveBtn.textContent = "Importing…";
      try {
        const result = await apiFetch(
          `/api/holder-review/${encodeURIComponent(item.statement_id)}/resolve`,
          { method: "POST", body: { mappings } }
        );
        const inserted = Number(result && result.rows_inserted) || 0;
        showToast(
          `Holder confirmed. Imported ${inserted} transaction${inserted === 1 ? "" : "s"}.`,
          "emerald"
        );
        await loadUnlockedData();
      } catch (err) {
        showAlert(error, err.message || "Could not resolve this statement.");
        resolveBtn.disabled = false;
        resolveBtn.textContent = "Confirm & Import";
      }
    });
    if (rows.length === 0) {
      card.appendChild(
        createEl("p", "muted-copy", "Every name is recognized. Confirm to finish importing.")
      );
    }
    actions.appendChild(resolveBtn);
    card.appendChild(actions);
    return card;
  }

  /* --------------------------------------------------------------------------
   * Budgets Tab
   * ------------------------------------------------------------------------ */

  async function loadBudgets() {
    state.budget.loading = true;
    renderViewStatus(els.budgetStatus, "loading", "Loading budgets…");
    clearNode(els.budgetList);
    els.budgetMonthLabel.textContent = formatMonthLong(state.budget.month);
    try {
      const [mode, month] = await Promise.all([
        apiFetch("/api/budgets/mode"),
        apiFetch(`/api/budgets/month?month=${encodeURIComponent(state.budget.month)}`),
      ]);
      state.budget.mode = (mode && mode.mode) || (month && month.mode) || "category";
      state.budget.data = month;
      state.budget.error = null;
    } catch (err) {
      state.budget.data = null;
      state.budget.error = err.message || "Could not load budgets.";
    }
    state.budget.loading = false;
    renderBudgets();
  }

  function renderBudgets() {
    els.budgetMonthLabel.textContent = formatMonthLong(state.budget.month);
    for (const btn of els.budgetModeToggle) {
      const active = btn.dataset.budgetMode === state.budget.mode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    }
    clearNode(els.budgetList);

    if (state.budget.error) {
      els.budgetRtaCard.hidden = true;
      els.budgetSummary.textContent = "";
      renderViewStatus(els.budgetStatus, "error", state.budget.error, loadBudgets);
      return;
    }
    const data = state.budget.data;
    if (!data) return;

    const zeroBased = state.budget.mode === "zero_based";
    els.budgetRtaCard.hidden = !zeroBased;
    if (zeroBased) {
      const rta = Number(data.ready_to_assign_cents) || 0;
      els.budgetRta.textContent = formatCents(rta);
      els.budgetRta.classList.toggle("text-rose", rta < 0);
      els.budgetRta.classList.toggle("text-emerald", rta > 0);
      els.budgetRtaSub.textContent = `Income ${formatCents(data.income_cents)} · Assigned ${formatCents(data.assigned_total_cents)}`;
    }
    els.budgetSummary.textContent = `Assigned ${formatCents(data.assigned_total_cents)} · Income ${formatCents(data.income_cents)}`;

    const cats = Array.isArray(data.categories) ? data.categories : [];
    populateBudgetAddSelect(cats);
    if (cats.length === 0) {
      renderViewStatus(
        els.budgetStatus,
        "empty",
        `No budgets for ${formatMonthLong(state.budget.month)} yet. Add a category below to assign money to it.`
      );
      return;
    }
    renderViewStatus(els.budgetStatus, null);
    for (const cat of cats) {
      els.budgetList.appendChild(buildBudgetRow(cat));
    }
  }

  function populateBudgetAddSelect(budgeted) {
    const taken = new Set(budgeted.map((c) => c.category_id));
    const available = getAllCategories().filter((c) => !taken.has(c.category_id));
    const select = buildCategorySelect(available, null);
    clearNode(els.budgetAddCategory);
    while (select.firstChild) els.budgetAddCategory.appendChild(select.firstChild);
    els.budgetAddCategory.value = "";
  }

  function buildBudgetRow(cat) {
    const row = createEl("div", "budget-row");
    const name = cat.category_name || formatCategoryLabel(cat.category_id);

    const head = createEl("div", "budget-row-head");
    const nameWrap = createEl("div", "budget-name-wrap");
    nameWrap.appendChild(createEl("span", "cat-name", name));
    if (cat.status) {
      const st = String(cat.status).toLowerCase();
      const cls =
        st.includes("over") ? "pill pill-rose" : st.includes("near") || st.includes("warn") ? "pill pill-amber" : "pill pill-muted";
      nameWrap.appendChild(createEl("span", cls, formatAccountType(cat.status)));
    }
    head.appendChild(nameWrap);

    const available = Number(cat.available_cents) || 0;
    const availWrap = createEl("div", "budget-available");
    availWrap.appendChild(createEl("span", "eq-label", "Available"));
    availWrap.appendChild(
      createEl("span", available < 0 ? "money text-rose budget-available-amt" : "money budget-available-amt", formatCents(available))
    );
    head.appendChild(availWrap);
    row.appendChild(head);

    const funded = (Number(cat.assigned_cents) || 0) + (Number(cat.carry_cents) || 0);
    const spent = Math.max(0, Number(cat.spent_cents) || 0);
    const progress = document.createElement("progress");
    progress.className = available < 0 ? "cat-progress is-over" : "cat-progress";
    progress.max = Math.max(funded, spent, 1);
    progress.value = spent;
    progress.setAttribute("aria-label", `${name}: ${formatCents(spent)} spent of ${formatCents(funded)}`);
    row.appendChild(progress);

    const controls = createEl("div", "budget-controls");
    const assignField = createEl("div", "budget-assign");
    const inputId = nextUid("budget-assign");
    const label = createEl("label", "eq-label", "Assigned");
    label.htmlFor = inputId;
    const input = makeMoneyInput(cat.assigned_cents);
    input.id = inputId;
    assignField.appendChild(label);
    assignField.appendChild(input);
    controls.appendChild(assignField);

    const facts = createEl("div", "budget-facts");
    facts.appendChild(createEl("span", "mono-subtle money", `Spent ${formatCents(cat.spent_cents)}`));
    if (Number(cat.carry_cents)) {
      facts.appendChild(createEl("span", "mono-subtle money", `Carry ${formatCents(cat.carry_cents, { showPlus: true })}`));
    }
    controls.appendChild(facts);

    const rollLabel = createEl("label", "checkbox-label");
    const rollBox = document.createElement("input");
    rollBox.type = "checkbox";
    rollBox.checked = Boolean(cat.rollover);
    rollLabel.appendChild(rollBox);
    rollLabel.appendChild(document.createTextNode("Rollover"));
    controls.appendChild(rollLabel);
    row.appendChild(controls);

    const rowError = createEl("div", "inline-error");
    rowError.setAttribute("role", "alert");
    rowError.hidden = true;
    row.appendChild(rowError);

    const saveAssigned = async () => {
      const cents = parseDollarsToCents(input.value);
      if (cents === null) {
        showAlert(rowError, "Enter a dollar amount like 250 or 250.00.");
        input.setAttribute("aria-invalid", "true");
        return;
      }
      input.removeAttribute("aria-invalid");
      showAlert(rowError, "");
      if (cents === Number(cat.assigned_cents)) return;
      input.disabled = true;
      try {
        await apiFetch(
          `/api/budgets/month/${encodeURIComponent(state.budget.month)}/${encodeURIComponent(cat.category_id)}`,
          { method: "PUT", body: { assigned_cents: cents } }
        );
        showToast(`${name}: assigned ${formatCents(cents)}.`, "emerald");
        await loadBudgets();
      } catch (err) {
        input.disabled = false;
        showAlert(rowError, err.message || "Could not save the assignment.");
      }
    };
    input.addEventListener("change", saveAssigned);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        input.blur();
      }
    });

    rollBox.addEventListener("change", async () => {
      const wanted = rollBox.checked;
      rollBox.disabled = true;
      showAlert(rowError, "");
      try {
        await apiFetch(`/api/budgets/${encodeURIComponent(cat.category_id)}/rollover`, {
          method: "PUT",
          body: { rollover: wanted },
        });
        showToast(`${name}: rollover ${wanted ? "on" : "off"}.`, "emerald");
        await loadBudgets();
      } catch (err) {
        rollBox.checked = !wanted;
        rollBox.disabled = false;
        const message =
          err.status === 409
            ? "Set a monthly budget first (Advisor → Monthly Budgets), then turn on rollover."
            : err.message || "Could not change rollover.";
        showAlert(rowError, message);
      }
    });
    return row;
  }

  async function handleBudgetAssignAdd(event) {
    event.preventDefault();
    const categoryId = els.budgetAddCategory.value;
    const cents = parseDollarsToCents(els.budgetAddAmount.value);
    if (!categoryId) {
      showToast("Choose a category to budget.", "amber");
      els.budgetAddCategory.focus();
      return;
    }
    if (cents === null) {
      showToast("Enter a dollar amount like 250 or 250.00.", "amber");
      els.budgetAddAmount.focus();
      return;
    }
    els.btnBudgetAdd.disabled = true;
    try {
      await apiFetch(
        `/api/budgets/month/${encodeURIComponent(state.budget.month)}/${encodeURIComponent(categoryId)}`,
        { method: "PUT", body: { assigned_cents: cents } }
      );
      els.budgetAddAmount.value = "";
      showToast(`${formatCategoryLabel(categoryId)}: assigned ${formatCents(cents)}.`, "emerald");
      await loadBudgets();
    } catch (err) {
      showToast(err.message || "Could not assign budget.", "rose");
    } finally {
      els.btnBudgetAdd.disabled = false;
    }
  }

  async function setBudgetMode(mode) {
    if (mode === state.budget.mode) return;
    try {
      const res = await apiFetch("/api/budgets/mode", { method: "PUT", body: { mode } });
      state.budget.mode = (res && res.mode) || mode;
      showToast(mode === "zero_based" ? "Zero-based budgeting on." : "Category budgeting on.", "emerald");
      await loadBudgets();
    } catch (err) {
      showToast(err.message || "Could not change budget mode.", "rose");
    }
  }

  /* --------------------------------------------------------------------------
   * Goals Tab
   * ------------------------------------------------------------------------ */

  async function loadGoals() {
    renderViewStatus(els.goalsStatus, "loading", "Loading goals…");
    clearNode(els.goalsList);
    try {
      const data = await apiFetch(
        `/api/goals${state.goals.showArchived ? "?include_archived=true" : ""}`
      );
      state.goals.items = data && Array.isArray(data.items) ? data.items : [];
      state.goals.error = null;
    } catch (err) {
      state.goals.items = [];
      state.goals.error = err.message || "Could not load goals.";
    }
    renderGoals();
  }

  function renderGoals() {
    clearNode(els.goalsList);
    if (state.goals.error) {
      renderViewStatus(els.goalsStatus, "error", state.goals.error, loadGoals);
      return;
    }
    if (state.goals.items.length === 0) {
      renderViewStatus(els.goalsStatus, "empty", "No goals yet. Create one to start tracking progress.");
      return;
    }
    renderViewStatus(els.goalsStatus, null);
    for (const goal of state.goals.items) {
      els.goalsList.appendChild(buildGoalCard(goal));
    }
  }

  function buildGoalCard(goal) {
    const card = createEl("article", goal.archived ? "card goal-card is-archived" : "card goal-card");
    const titleId = nextUid("goal-title");
    card.setAttribute("aria-labelledby", titleId);

    const head = createEl("div", "goal-head");
    const titleWrap = createEl("div", "goal-title-wrap");
    const title = createEl("h3", "goal-name", goal.name);
    title.id = titleId;
    titleWrap.appendChild(title);
    const pills = createEl("div", "review-meta-row");
    pills.appendChild(createEl("span", "pill", GOAL_KIND_LABELS[goal.kind] || formatAccountType(goal.kind)));
    if (goal.archived) {
      pills.appendChild(createEl("span", "pill pill-muted", "Archived"));
    } else {
      pills.appendChild(
        createEl("span", goal.on_track ? "pill pill-emerald" : "pill pill-amber", goal.on_track ? "On track" : "Behind")
      );
    }
    titleWrap.appendChild(pills);
    head.appendChild(titleWrap);

    const amounts = createEl("div", "goal-amounts");
    amounts.appendChild(createEl("span", "goal-current money", formatCents(goal.current_cents)));
    amounts.appendChild(createEl("span", "mono-subtle money", `of ${formatCents(goal.target_cents)}`));
    head.appendChild(amounts);
    card.appendChild(head);

    const pct = Math.max(0, Math.min(100, Number(goal.pct_complete) || 0));
    const progress = document.createElement("progress");
    progress.className = "cat-progress goal-progress";
    progress.max = 100;
    progress.value = pct;
    progress.setAttribute("aria-label", `${goal.name}: ${pct}% complete`);
    card.appendChild(progress);

    const facts = createEl("div", "goal-facts");
    facts.appendChild(createEl("span", "mono-subtle", `${pct}% complete`));
    facts.appendChild(
      createEl(
        "span",
        "mono-subtle",
        goal.target_date ? `Target ${formatShortDate(goal.target_date, true)}` : "No target date"
      )
    );
    if (Number(goal.monthly_contribution_cents) > 0) {
      facts.appendChild(createEl("span", "mono-subtle money", `${formatCents(goal.monthly_contribution_cents)}/mo`));
    }
    if (goal.target_date) {
      facts.appendChild(createEl("span", "mono-subtle money", `Projected ${formatCents(goal.projected_cents)}`));
    }
    if (goal.payoff_date) {
      facts.appendChild(createEl("span", "mono-subtle", `Payoff ${formatShortDate(goal.payoff_date, true)}`));
    }
    if (goal.linked_account_id) {
      const acct = getKnownAccounts().find((a) => a.account_id === goal.linked_account_id);
      facts.appendChild(createEl("span", "pill", acct ? acct.display_label : "Linked account"));
    }
    card.appendChild(facts);

    if (goal.archived) return card;

    const actions = createEl("div", "form-actions");
    const contribForm = createEl("form", "goal-contrib-form");
    contribForm.noValidate = true;
    contribForm.hidden = true;

    const editBtn = makeButton("Edit", "btn btn-ghost btn-sm", () => openGoalForm(goal), `Edit ${goal.name}`);
    const contribBtn = makeButton("Add Contribution", "btn btn-ghost btn-sm", null, `Add contribution to ${goal.name}`);
    contribBtn.setAttribute("aria-expanded", "false");
    const archiveBtn = makeButton("Archive", "btn btn-outline-danger btn-sm", null, `Archive ${goal.name}`);
    let archiveArmed = false;
    archiveBtn.addEventListener("click", async () => {
      if (!archiveArmed) {
        archiveArmed = true;
        archiveBtn.textContent = "Confirm Archive";
        window.setTimeout(() => {
          archiveArmed = false;
          archiveBtn.textContent = "Archive";
        }, 4000);
        return;
      }
      archiveBtn.disabled = true;
      try {
        await apiFetch(`/api/goals/${encodeURIComponent(goal.goal_id)}/archive`, { method: "POST" });
        showToast(`Archived “${goal.name}”.`, "emerald");
        await loadGoals();
      } catch (err) {
        archiveBtn.disabled = false;
        showToast(err.message || "Could not archive goal.", "rose");
      }
    });

    const monthId = nextUid("contrib-month");
    const amtId = nextUid("contrib-amt");
    const monthField = createEl("div", "field");
    const monthLabel = createEl("label", "", "Month");
    monthLabel.htmlFor = monthId;
    const monthInput = document.createElement("input");
    monthInput.type = "month";
    monthInput.id = monthId;
    monthInput.value = currentMonthKey();
    monthField.appendChild(monthLabel);
    monthField.appendChild(monthInput);
    const amtField = createEl("div", "field");
    const amtLabel = createEl("label", "", "Amount ($)");
    amtLabel.htmlFor = amtId;
    const amtInput = makeMoneyInput(null);
    amtInput.id = amtId;
    amtField.appendChild(amtLabel);
    amtField.appendChild(amtInput);
    const contribSave = createEl("button", "btn btn-primary btn-sm", "Save");
    contribSave.type = "submit";
    const contribError = createEl("div", "inline-error");
    contribError.setAttribute("role", "alert");
    contribError.hidden = true;
    contribForm.appendChild(monthField);
    contribForm.appendChild(amtField);
    contribForm.appendChild(contribSave);
    contribForm.appendChild(contribError);

    contribBtn.addEventListener("click", () => {
      contribForm.hidden = !contribForm.hidden;
      contribBtn.setAttribute("aria-expanded", String(!contribForm.hidden));
      if (!contribForm.hidden) amtInput.focus();
    });
    contribForm.addEventListener("submit", async (event) => {
      event.preventDefault();
      const cents = parseDollarsToCents(amtInput.value);
      if (!/^\d{4}-(0[1-9]|1[0-2])$/.test(monthInput.value)) {
        showAlert(contribError, "Pick a month.");
        monthInput.focus();
        return;
      }
      if (cents === null || cents === 0) {
        showAlert(contribError, "Enter a contribution amount like 100 or 100.00.");
        amtInput.focus();
        return;
      }
      showAlert(contribError, "");
      contribSave.disabled = true;
      try {
        await apiFetch(`/api/goals/${encodeURIComponent(goal.goal_id)}/contributions`, {
          method: "POST",
          body: { month: monthInput.value, amount_cents: cents },
        });
        showToast(`Added ${formatCents(cents)} to “${goal.name}”.`, "emerald");
        await loadGoals();
      } catch (err) {
        contribSave.disabled = false;
        showAlert(contribError, err.message || "Could not save contribution.");
      }
    });

    actions.appendChild(editBtn);
    actions.appendChild(contribBtn);
    actions.appendChild(archiveBtn);
    card.appendChild(actions);
    card.appendChild(contribForm);
    return card;
  }

  function populateGoalAccountSelect(selectedId) {
    clearNode(els.goalAccount);
    const none = document.createElement("option");
    none.value = "";
    none.textContent = "None";
    els.goalAccount.appendChild(none);
    for (const acct of getKnownAccounts()) {
      const opt = document.createElement("option");
      opt.value = acct.account_id;
      opt.textContent = acct.display_label || formatAccountType(acct.account_type);
      els.goalAccount.appendChild(opt);
    }
    els.goalAccount.value = selectedId || "";
  }

  function openGoalForm(goal) {
    state.goals.editingId = goal ? goal.goal_id : null;
    els.goalFormTitle.textContent = goal ? `Edit “${goal.name}”` : "New Goal";
    els.goalName.value = goal ? goal.name : "";
    els.goalKind.value = goal ? goal.kind : "savings";
    els.goalTarget.value = goal ? centsToInputValue(goal.target_cents) : "";
    els.goalDate.value = goal && goal.target_date ? goal.target_date : "";
    els.goalMonthly.value = goal && Number(goal.monthly_contribution_cents) ? centsToInputValue(goal.monthly_contribution_cents) : "";
    populateGoalAccountSelect(goal ? goal.linked_account_id : "");
    showAlert(els.goalFormError, "");
    els.goalFormCard.hidden = false;
    els.btnGoalNew.setAttribute("aria-expanded", "true");
    els.goalName.focus();
  }

  function closeGoalForm() {
    state.goals.editingId = null;
    els.goalFormCard.hidden = true;
    els.btnGoalNew.setAttribute("aria-expanded", "false");
  }

  async function handleGoalSubmit(event) {
    event.preventDefault();
    showAlert(els.goalFormError, "");
    const name = els.goalName.value.trim();
    const target = parseDollarsToCents(els.goalTarget.value);
    const monthlyRaw = els.goalMonthly.value.trim();
    const monthly = monthlyRaw ? parseDollarsToCents(monthlyRaw) : 0;
    if (!name) {
      showAlert(els.goalFormError, "Give the goal a name.");
      els.goalName.focus();
      return;
    }
    if (target === null || target <= 0) {
      showAlert(els.goalFormError, "Enter a target amount greater than zero.");
      els.goalTarget.focus();
      return;
    }
    if (monthly === null) {
      showAlert(els.goalFormError, "Monthly contribution must be a dollar amount like 200.00.");
      els.goalMonthly.focus();
      return;
    }
    const body = {
      name,
      kind: els.goalKind.value,
      target_cents: target,
      target_date: els.goalDate.value || null,
      monthly_contribution_cents: monthly,
      linked_account_id: els.goalAccount.value || null,
    };
    const editing = state.goals.editingId;
    els.btnGoalSave.disabled = true;
    try {
      await apiFetch(editing ? `/api/goals/${encodeURIComponent(editing)}` : "/api/goals", {
        method: editing ? "PUT" : "POST",
        body,
      });
      showToast(editing ? "Goal updated." : "Goal created.", "emerald");
      closeGoalForm();
      await loadGoals();
      els.btnGoalNew.focus();
    } catch (err) {
      showAlert(els.goalFormError, err.message || "Could not save goal.");
    } finally {
      els.btnGoalSave.disabled = false;
    }
  }

  /* --------------------------------------------------------------------------
   * Transactions: tags, note, and split editor
   * ------------------------------------------------------------------------ */

  async function loadTags() {
    try {
      const data = await apiFetch("/api/tags");
      state.tags = data && Array.isArray(data.items) ? data.items : [];
    } catch (_err) {
      state.tags = [];
    }
  }

  function tagIdsForNames(names) {
    const byName = new Map(state.tags.map((t) => [String(t.name).toLowerCase(), t.tag_id]));
    const ids = [];
    for (const n of names || []) {
      const id = byName.get(String(n).toLowerCase());
      if (id) ids.push(id);
    }
    return ids;
  }

  function buildTagChips(names) {
    const wrap = createEl("div", "tag-chips");
    for (const n of names || []) {
      wrap.appendChild(createEl("span", "tag-chip", n));
    }
    return wrap;
  }

  function buildTxDetailRow(tx, onChanged) {
    const tr = createEl("tr", "tx-detail-row");
    const td = document.createElement("td");
    td.colSpan = 7;
    const panel = createEl("div", "tx-detail");
    td.appendChild(panel);
    tr.appendChild(td);
    const primaryName = tx.normalized_merchant || tx.raw_description || "transaction";

    // --- Tags ---
    const tagSection = createEl("section", "tx-detail-section");
    tagSection.setAttribute("aria-label", `Tags for ${primaryName}`);
    tagSection.appendChild(createEl("h3", "tx-detail-title", "Tags"));
    const selected = new Set(tagIdsForNames(tx.tags));
    const tagPicker = createEl("div", "tag-chips");
    const renderPicker = () => {
      clearNode(tagPicker);
      if (state.tags.length === 0) {
        tagPicker.appendChild(createEl("span", "mono-subtle", "No tags yet. Create one below."));
      }
      for (const tag of state.tags) {
        const on = selected.has(tag.tag_id);
        const chip = makeButton(tag.name, on ? "tag-chip tag-toggle is-on" : "tag-chip tag-toggle");
        chip.setAttribute("aria-pressed", String(on));
        chip.addEventListener("click", () => {
          if (selected.has(tag.tag_id)) selected.delete(tag.tag_id);
          else selected.add(tag.tag_id);
          renderPicker();
          const again = Array.from(tagPicker.querySelectorAll("button")).find((b) => b.textContent === tag.name);
          if (again) again.focus();
        });
        tagPicker.appendChild(chip);
      }
    };
    renderPicker();
    tagSection.appendChild(tagPicker);

    const newTagRow = createEl("div", "inline-form");
    const newTagInput = document.createElement("input");
    newTagInput.type = "text";
    newTagInput.maxLength = 60;
    newTagInput.placeholder = "New tag";
    newTagInput.setAttribute("aria-label", "New tag name");
    const addTagBtn = makeButton("Create Tag", "btn btn-ghost btn-sm");
    const saveTagsBtn = makeButton("Save Tags", "btn btn-primary btn-sm");
    const createTag = async () => {
      const name = newTagInput.value.trim();
      if (!name) {
        newTagInput.focus();
        return;
      }
      addTagBtn.disabled = true;
      try {
        const res = await apiFetch("/api/tags", { method: "POST", body: { name } });
        const tag = res && (res.tag || res);
        await loadTags();
        const created = (tag && tag.tag_id && tag) || state.tags.find((t) => t.name.toLowerCase() === name.toLowerCase());
        if (created) selected.add(created.tag_id);
        newTagInput.value = "";
        renderPicker();
      } catch (err) {
        if (err.status === 409) {
          await loadTags();
          const existing = state.tags.find((t) => t.name.toLowerCase() === name.toLowerCase());
          if (existing) selected.add(existing.tag_id);
          newTagInput.value = "";
          renderPicker();
        } else {
          showToast(err.message || "Could not create tag.", "rose");
        }
      } finally {
        addTagBtn.disabled = false;
      }
    };
    addTagBtn.addEventListener("click", createTag);
    newTagInput.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        createTag();
      }
    });
    saveTagsBtn.addEventListener("click", async () => {
      saveTagsBtn.disabled = true;
      try {
        const res = await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}/tags`, {
          method: "PUT",
          body: { tag_ids: Array.from(selected) },
        });
        if (res && res.transaction) tx.tags = res.transaction.tags;
        showToast("Tags saved.", "emerald");
        onChanged();
      } catch (err) {
        showToast(err.message || "Could not save tags.", "rose");
      } finally {
        saveTagsBtn.disabled = false;
      }
    });
    newTagRow.appendChild(newTagInput);
    newTagRow.appendChild(addTagBtn);
    newTagRow.appendChild(saveTagsBtn);
    tagSection.appendChild(newTagRow);
    panel.appendChild(tagSection);

    // --- Note ---
    const noteSection = createEl("section", "tx-detail-section");
    noteSection.setAttribute("aria-label", `Note for ${primaryName}`);
    noteSection.appendChild(createEl("h3", "tx-detail-title", "Note"));
    const noteId = nextUid("tx-note");
    const noteLabel = createEl("label", "sr-only", `Note for ${primaryName}`);
    noteLabel.htmlFor = noteId;
    const noteArea = document.createElement("textarea");
    noteArea.id = noteId;
    noteArea.rows = 2;
    noteArea.maxLength = 500;
    noteArea.className = "note-input";
    noteArea.placeholder = "Add a note…";
    noteArea.value = tx.note || "";
    const saveNoteBtn = makeButton("Save Note", "btn btn-primary btn-sm");
    saveNoteBtn.addEventListener("click", async () => {
      saveNoteBtn.disabled = true;
      try {
        const text = noteArea.value.trim();
        const res = await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}/note`, {
          method: "PUT",
          body: { note: text || null },
        });
        tx.note = res && res.transaction ? res.transaction.note : text;
        showToast("Note saved.", "emerald");
        onChanged();
      } catch (err) {
        showToast(err.message || "Could not save note.", "rose");
      } finally {
        saveNoteBtn.disabled = false;
      }
    });
    noteSection.appendChild(noteLabel);
    noteSection.appendChild(noteArea);
    const noteActions = createEl("div", "form-actions");
    noteActions.appendChild(saveNoteBtn);
    noteSection.appendChild(noteActions);
    panel.appendChild(noteSection);

    // --- Splits ---
    const splitSection = createEl("section", "tx-detail-section tx-detail-splits");
    splitSection.setAttribute("aria-label", `Split ${primaryName}`);
    splitSection.appendChild(createEl("h3", "tx-detail-title", "Split"));
    const splitStatus = createEl("div", "view-status");
    splitStatus.hidden = true;
    splitSection.appendChild(splitStatus);
    const splitBody = createEl("div", "split-editor");
    splitBody.hidden = true;
    splitSection.appendChild(splitBody);
    panel.appendChild(splitSection);

    const loadSplits = async () => {
      renderViewStatus(splitStatus, "loading", "Loading splits…");
      splitBody.hidden = true;
      try {
        const res = await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}/splits`);
        renderViewStatus(splitStatus, null);
        renderSplitEditor(splitBody, tx, res && Array.isArray(res.items) ? res.items : [], loadSplits);
        splitBody.hidden = false;
      } catch (err) {
        renderViewStatus(splitStatus, "error", err.message || "Could not load splits.", loadSplits);
      }
    };
    loadSplits();
    return tr;
  }

  function renderSplitEditor(container, tx, existing, reload) {
    clearNode(container);
    const parent = Number(tx.amount_cents) || 0;
    if (parent === 0) {
      container.appendChild(createEl("p", "muted-copy", "Zero-amount transactions cannot be split."));
      return;
    }
    const sign = parent < 0 ? -1 : 1;
    const total = Math.abs(parent);
    const categories = getAllCategories();
    const rows = [];

    const rowsWrap = createEl("div", "split-rows");
    const summary = createEl("div", "split-summary");
    summary.setAttribute("aria-live", "polite");
    const totalEl = createEl("span", "mono-subtle money", "");
    const remainingEl = createEl("span", "split-remaining money", "");
    summary.appendChild(totalEl);
    summary.appendChild(remainingEl);
    const hint = createEl("span", "mono-subtle split-hint", "");

    const saveBtn = makeButton("Save Split", "btn btn-primary btn-sm");
    const addBtn = makeButton("Add Row", "btn btn-ghost btn-sm");
    const clearBtn = makeButton("Remove Split", "btn btn-outline-danger btn-sm");
    clearBtn.hidden = existing.length === 0;

    const recompute = () => {
      let allocated = 0;
      let valid = rows.length >= 2;
      for (const r of rows) {
        const cents = parseDollarsToCents(r.amount.value);
        const bad = r.amount.value.trim() !== "" && (cents === null || cents === 0);
        r.amount.toggleAttribute("aria-invalid", bad);
        if (cents === null || cents === 0 || !r.category.value) valid = false;
        allocated += cents || 0;
      }
      const remaining = total - allocated;
      if (remaining !== 0) valid = false;
      totalEl.textContent = `Total ${formatCents(total)} · Allocated ${formatCents(allocated)}`;
      remainingEl.textContent = `Remaining ${formatCents(remaining)}`;
      remainingEl.className = remaining === 0 ? "split-remaining money text-emerald" : "split-remaining money text-rose";
      if (rows.length < 2) hint.textContent = "A split needs at least 2 rows.";
      else if (remaining !== 0) hint.textContent = "Rows must add up exactly to the transaction amount.";
      else if (!valid) hint.textContent = "Every row needs a category and an amount.";
      else hint.textContent = "Ready to save.";
      saveBtn.disabled = !valid;
      for (const r of rows) r.remove.disabled = rows.length <= 2;
    };

    const addRow = (categoryId, cents) => {
      const idx = rows.length + 1;
      const row = createEl("div", "split-row");
      const category = buildCategorySelect(categories, categoryId);
      category.className = "split-category";
      category.setAttribute("aria-label", `Split ${idx} category`);
      const amount = makeMoneyInput(cents ? Math.abs(cents) : null, `Split ${idx} amount in dollars`);
      const remove = makeButton("×", "btn btn-ghost btn-sm icon-btn", null, `Remove split row ${idx}`);
      const entry = { row, category, amount, remove };
      remove.addEventListener("click", () => {
        const at = rows.indexOf(entry);
        if (at >= 0) rows.splice(at, 1);
        row.remove();
        recompute();
        const next = rows[Math.min(at, rows.length - 1)];
        if (next) next.amount.focus();
      });
      category.addEventListener("change", recompute);
      amount.addEventListener("input", recompute);
      row.appendChild(category);
      row.appendChild(amount);
      row.appendChild(remove);
      rowsWrap.appendChild(row);
      rows.push(entry);
      return entry;
    };

    if (existing.length > 0) {
      for (const s of existing) addRow(s.category_id, s.amount_cents);
    } else {
      addRow(tx.category_id, total);
      addRow("", null);
    }

    addBtn.addEventListener("click", () => {
      const entry = addRow("", null);
      recompute();
      entry.category.focus();
    });

    saveBtn.addEventListener("click", async () => {
      const splits = rows.map((r) => ({
        category_id: r.category.value,
        amount_cents: sign * parseDollarsToCents(r.amount.value),
      }));
      saveBtn.disabled = true;
      try {
        await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}/splits`, {
          method: "PUT",
          body: { splits },
        });
        showToast(`Split into ${splits.length} categories.`, "emerald");
        await reload();
      } catch (err) {
        showToast(err.message || "Could not save split.", "rose");
        recompute();
      }
    });

    clearBtn.addEventListener("click", async () => {
      clearBtn.disabled = true;
      try {
        await apiFetch(`/api/transactions/${encodeURIComponent(tx.tx_id)}/splits`, {
          method: "PUT",
          body: { splits: [] },
        });
        showToast("Split removed.", "emerald");
        await reload();
      } catch (err) {
        clearBtn.disabled = false;
        showToast(err.message || "Could not remove split.", "rose");
      }
    });

    container.appendChild(rowsWrap);
    container.appendChild(summary);
    container.appendChild(hint);
    const actions = createEl("div", "form-actions");
    actions.appendChild(addBtn);
    actions.appendChild(saveBtn);
    actions.appendChild(clearBtn);
    container.appendChild(actions);
    recompute();
  }

  /* --------------------------------------------------------------------------
   * Wave 1.8 loading, reset, and top-bar offset for the Ask slide-over
   * ------------------------------------------------------------------------ */

  async function loadWave18Extras() {
    await Promise.all([
      loadAlerts(),
      loadForecast(),
      loadHolderReview(),
      loadAccountReview(),
      loadTags(),
    ]);
    if (state.activeTab === "budgets") await loadBudgets();
    else if (state.activeTab === "goals") await loadGoals();
  }

  function resetWave18State() {
    state.alerts.items = [];
    state.alerts.error = null;
    setAlertsOpen(false);
    renderAlerts();
    state.forecast.data = null;
    state.forecast.error = null;
    clearNode(els.forecastEvents);
    els.forecastBody.hidden = true;
    renderViewStatus(els.forecastStatus, null);
    state.lockEpoch += 1;
    state.holderReview = { items: [], error: null, loading: true };
    state.accountReview = { items: [], accounts: [], error: null, loading: true };
    clearNode(els.accountReviewList);
    els.accountReviewSection.hidden = true;
    state.people = [];
    clearNode(els.holderReviewList);
    els.holderReviewSection.hidden = true;
    state.budget.data = null;
    state.budget.error = null;
    clearNode(els.budgetList);
    els.budgetRtaCard.hidden = true;
    state.goals.items = [];
    state.goals.error = null;
    clearNode(els.goalsList);
    closeGoalForm();
    state.tags = [];
    state.txExpanded.clear();
  }

  // Keep the Ask Paydar slide-over below the sticky top bar so Lock stays clickable.
  function syncTopbarOffset() {
    const topbar = els.screenMain.querySelector(".topbar");
    if (!topbar) return;
    const height = els.screenMain.hidden ? 0 : Math.ceil(topbar.getBoundingClientRect().bottom);
    document.documentElement.style.setProperty("--topbar-offset", `${Math.max(0, height)}px`);
  }

  function bindWave18Events() {
    els.btnAlerts.addEventListener("click", (event) => {
      event.stopPropagation();
      setAlertsOpen(!state.alerts.open);
    });
    els.btnAlertsReadAll.addEventListener("click", markAllAlertsRead);
    document.addEventListener("click", (event) => {
      if (state.alerts.open && !event.target.closest(".alerts-wrap")) setAlertsOpen(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && state.alerts.open) {
        event.preventDefault();
        setAlertsOpen(false);
        els.btnAlerts.focus();
      }
    });

    for (const btn of els.forecastToggle) {
      btn.addEventListener("click", () => {
        const days = Number(btn.dataset.forecastDays);
        if (days === state.forecast.days) return;
        state.forecast.days = days;
        loadForecast();
      });
    }

    els.btnBudgetPrev.addEventListener("click", () => {
      state.budget.month = shiftMonthKey(state.budget.month, -1);
      loadBudgets();
    });
    els.btnBudgetNext.addEventListener("click", () => {
      state.budget.month = shiftMonthKey(state.budget.month, 1);
      loadBudgets();
    });
    for (const btn of els.budgetModeToggle) {
      btn.addEventListener("click", () => setBudgetMode(btn.dataset.budgetMode));
    }
    els.formBudgetAssign.addEventListener("submit", handleBudgetAssignAdd);

    els.btnGoalNew.addEventListener("click", () => {
      if (!els.goalFormCard.hidden && !state.goals.editingId) {
        closeGoalForm();
      } else {
        openGoalForm(null);
      }
    });
    els.btnGoalCancel.addEventListener("click", () => {
      closeGoalForm();
      els.btnGoalNew.focus();
    });
    els.formGoal.addEventListener("submit", handleGoalSubmit);
    els.goalsShowArchived.addEventListener("change", () => {
      state.goals.showArchived = els.goalsShowArchived.checked;
      loadGoals();
    });

    const topbar = els.screenMain.querySelector(".topbar");
    if (topbar && "ResizeObserver" in window) {
      new ResizeObserver(syncTopbarOffset).observe(topbar);
    }
    window.addEventListener("resize", syncTopbarOffset);
  }

  /* --------------------------------------------------------------------------
   * Event Wiring & Boot
   * ------------------------------------------------------------------------ */

  function bindEvents() {
    els.formInit.addEventListener("submit", handleInitSubmit);
    els.formUnlock.addEventListener("submit", handleUnlockSubmit);
    els.formAddAccount.addEventListener("submit", handleAddAccount);
    els.formAdvisorPreview.addEventListener("submit", handleAdvisorPreview);
    els.btnAdvisorApprove.addEventListener("click", handleAdvisorApprove);
    if (els.chatFab) {
      els.chatFab.addEventListener("click", openChatDrawer);
    }
    if (els.btnOpenChatAdvisor) {
      els.btnOpenChatAdvisor.addEventListener("click", openChatDrawer);
    }
    if (els.btnChatClose) {
      els.btnChatClose.addEventListener("click", closeChatDrawer);
    }
    if (els.btnChatClear) {
      els.btnChatClear.addEventListener("click", clearChatHistory);
    }
    if (els.chatModelSelect) {
      els.chatModelSelect.addEventListener("change", () => {
        state.chatSelectedModel = els.chatModelSelect.value;
      });
    }
    if (els.chatForm) {
      els.chatForm.addEventListener("submit", handleChatSubmit);
    }
    if (els.chatInput) {
      els.chatInput.addEventListener("input", autoResizeChatInput);
      els.chatInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          handleChatSubmit(event);
        }
      });
    }
    if (els.chatWelcome) {
      els.chatWelcome.addEventListener("click", (event) => {
        const chip = event.target.closest(".chat-chip");
        if (!chip) return;
        const prompt = chip.getAttribute("data-prompt");
        if (prompt) {
          sendChatQuestion(prompt);
        }
      });
    }
    document.addEventListener("keydown", (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        if (!els.screenMain.hidden) {
          event.preventDefault();
          toggleChatDrawer();
        }
      } else if (event.key === "Escape" && state.chatOpen) {
        event.preventDefault();
        closeChatDrawer();
      }
    });
    if (els.formTxFilter) {
      els.formTxFilter.addEventListener("submit", handleTxFilterSubmit);
    }
    if (els.btnTxExport) {
      els.btnTxExport.addEventListener("click", handleTxExport);
    }
    if (els.formManualBalance) {
      els.formManualBalance.addEventListener("submit", handleManualBalanceAdd);
    }
    if (els.formPayrollProfile) {
      els.formPayrollProfile.addEventListener("submit", handlePayrollSave);
    }
    if (els.formDebtPlan) {
      els.formDebtPlan.addEventListener("submit", handleDebtPlanCompare);
    }
    if (els.formBudgetUpsert) {
      els.formBudgetUpsert.addEventListener("submit", handleBudgetUpsert);
    }
    if (els.btnCreateBackup) {
      els.btnCreateBackup.addEventListener("click", handleCreateBackup);
    }
    els.inputUploadStatement.addEventListener("change", handleStatementUpload);

    els.btnCopyRecovery.addEventListener("click", async () => {
      const key = els.recoveryKeyValue.textContent || "";
      if (!key) return;
      try {
        await navigator.clipboard.writeText(key);
        els.btnCopyRecovery.textContent = "Copied";
        window.setTimeout(() => {
          els.btnCopyRecovery.textContent = "Copy Key";
        }, 2000);
      } catch (_err) {
        showToast("Select and copy the recovery key manually.", "amber");
      }
    });

    els.btnRecoveryConfirmed.addEventListener("click", async () => {
      els.recoveryKeyValue.textContent = "";
      els.initRecoveryPanel.hidden = true;
      els.initFormPanel.hidden = false;
      const status = await refreshStatus().catch(() => null);
      if (status && status.unlocked) {
        await loadUnlockedData();
        setActiveScreen("main");
      } else {
        setActiveScreen("unlock");
      }
    });

    for (const btn of els.navTabs) {
      btn.addEventListener("click", () => {
        setActiveTab(btn.dataset.tab);
      });
    }

    els.btnGotoReview.addEventListener("click", () => setActiveTab("review"));
    if (els.cockpitPeriodSelect) {
      els.cockpitPeriodSelect.addEventListener("change", () => {
        loadDashboardForPeriod(els.cockpitPeriodSelect.value);
      });
    }
    if (els.btnAutoClassify) {
      els.btnAutoClassify.addEventListener("click", handleAutoClassify);
    }
    if (els.btnCockpitAutoClassify) {
      els.btnCockpitAutoClassify.addEventListener("click", handleAutoClassify);
    }
    els.btnReviewBackCockpit.addEventListener("click", () => setActiveTab("cockpit"));
    els.btnReviewScan.addEventListener("click", () => runInboxScan("retain"));
    els.btnQuickScan.addEventListener("click", () => runInboxScan("retain"));
    els.btnScanRetain.addEventListener("click", () => runInboxScan("retain"));
    els.btnScanAbsorb.addEventListener("click", () => runInboxScan("absorb"));

    els.btnPrivacyToggle.addEventListener("click", () => setPrivacyBlur(!state.privacyBlur));
    els.btnLockVault.addEventListener("click", handleLockVault);

    document.addEventListener("keydown", handleKeyDown);
    bindWave18Events();
  }

  async function boot() {
    bindEvents();

    try {
      const savedPrivacy = window.sessionStorage.getItem("paydar_privacy_blur");
      if (savedPrivacy === "1") setPrivacyBlur(true);
    } catch (_err) {
      // Ignore storage errors
    }

    setActiveScreen("loading");
    try {
      const status = await refreshStatus();
      if (!status.initialized) {
        setActiveScreen("init");
      } else if (!status.unlocked) {
        setActiveScreen("unlock");
      } else {
        await loadUnlockedData();
        setActiveScreen("main");
        setActiveTab("cockpit");
      }
    } catch (err) {
      showToast(err.message || "Unable to reach local Paydar server.", "rose");
      setActiveScreen("unlock");
      showAlert(els.unlockError, "Unable to reach local Paydar server on 127.0.0.1.");
    }
  }

  boot();
})();
