import {
    requestJson,
    requestErrorMessage,
    effectiveCountClass,
    formatLastSync,
    formatHistoryTimestamp,
    computeDashboardCounts,
    sortReposForDisplay,
    isReadyCandidate,
    isSelectableCandidate,
    listErrorMessage,
    isSyncableRepository,
    isSyncConfirmedRepository,
    isCheckError,
    computeProgress,
    finalizePreviewCounters,
    getPreviewProgressState,
    getSyncProgressState,
    getSyncProgressUiState,
    dedupeRepositoriesByName,
    mergePreviewResult,
    mergePreviewError,
    mergeOperationResults,
    operationCountsAfter,
    getUnexpectedStates,
    getForkFlagErrors,
    getUpstreamLabel,
    summarizeSyncResults,
    createSyncConfirmation,
} from "./utils.js?v=20261227a";

const WELCOME_URL = `${window.location.origin}/?switch=1`;
const BATCH_CHECK_SIZE = 10;
const CHECK_TIMEOUT_MS = 20000;
const PREFLIGHT_TIMEOUT_MS = 60000;
const SYNC_POLL_MS = 1500;
// A page reload within this time shows the saved results instead of checking every fork again.
const SAVED_RESULTS_MS = 10 * 60 * 1000;
const SYNC_PREPARING_KEY_PREFIX = "dreamerol.syncPreparing";
const LAST_OPERATION_KEY_PREFIX = "dreamerol.lastOperation";
const SELECTION_KEY_PREFIX = "dreamerol.selection";
const DASHBOARD_SNAPSHOT_KEY_PREFIX = "dreamerol.dashboardSnapshot.20261128a";
const el = (id) => document.getElementById(id);
const userName = el("user-name");
const userAvatar = el("user-avatar");
const connectionStatus = el("connection-status");
const signoutButton = el("signout-button");
const switchAccountButton = el("switch-account-button");
const syncButton = el("sync-button");
const syncButtonTitle = syncButton.querySelector(".sync-title");
const syncAllButton = el("sync-all-button");
const syncEligibleCount = el("sync-eligible-count");
const searchInput = el("repo-search");
const refreshButton = el("refresh-button");
const filterSelect = el("status-filter");
const filterTrigger = el("status-filter-trigger");
const filterValueEl = el("status-filter-value");
const filterMenu = el("status-filter-menu");
const filterOptions = filterMenu ? [...filterMenu.querySelectorAll(".status-filter-option")] : [];
const statusMessage = el("status-message");

function getFilterValue() {
    return (filterSelect && filterSelect.dataset.value) || "all";
}
function setFilterValue(value, { emit = false } = {}) {
    if (!filterSelect) return;
    const allowed = filterOptions.some((o) => o.dataset.value === value) ? value : "all";
    filterSelect.dataset.value = allowed;
    if (filterValueEl) {
        const selected = filterOptions.find((o) => o.dataset.value === allowed);
        filterValueEl.textContent = selected ? selected.textContent : "ALL";
    }
    filterOptions.forEach((o) => {
        const selected = o.dataset.value === allowed;
        o.classList.toggle("is-selected", selected);
        o.setAttribute("aria-selected", selected ? "true" : "false");
        o.tabIndex = selected ? 0 : -1;
    });
    if (emit) {
        renderRepos();
        saveDashboardSnapshot();
    }
}
function openFilterMenu() {
    if (!filterMenu || !filterTrigger) return;
    filterMenu.hidden = false;
    filterTrigger.setAttribute("aria-expanded", "true");
    const current = getFilterValue();
    const active = filterOptions.find((o) => o.dataset.value === current) || filterOptions[0];
    filterOptions.forEach((o) => o.classList.toggle("is-active", o === active));
    if (active) active.focus();
}
function closeFilterMenu({ focusTrigger = false } = {}) {
    if (!filterMenu || !filterTrigger) return;
    if (filterMenu.hidden) return;
    filterMenu.hidden = true;
    filterTrigger.setAttribute("aria-expanded", "false");
    filterOptions.forEach((o) => o.classList.remove("is-active"));
    if (focusTrigger) filterTrigger.focus();
}
function moveFilterFocus(delta) {
    if (!filterOptions.length) return;
    const currentIndex = Math.max(0, filterOptions.findIndex((o) => o === document.activeElement));
    const next = filterOptions[(currentIndex + delta + filterOptions.length) % filterOptions.length];
    filterOptions.forEach((o) => o.classList.toggle("is-active", o === next));
    next.focus();
}
const repoList = el("repo-list");
const historyList = el("sync-history");
const previewPanel = el("preview-progress");
const previewLabel = el("preview-progress-label");
const previewCount = el("preview-progress-count");
const previewSpinner = el("preview-spinner");
const syncPanel = el("sync-progress");
const syncLabel = el("sync-progress-label");
const syncCount = el("sync-progress-count");
const syncSpinner = el("sync-spinner");
const syncCurrent = el("sync-current-info");
const syncConfirmModal = el("sync-confirm-modal");
const syncConfirmBackdrop = el("sync-confirm-backdrop");
const syncConfirmMessage = el("sync-confirm-message");
const syncConfirmConfirm = el("sync-confirm-confirm");
const syncConfirmCancel = el("sync-confirm-cancel");
const statsEls = {
    total: el("stat-total"),
    upToDate: el("stat-up-to-date"),
    toBeSynced: el("stat-to-be-synced"),
    unsyncable: el("stat-unsyncable"),
    aheadNote: el("ahead-note"),
};
const summaryEls = {
    status: el("summary-status"),
    total: el("summary-total"),
    upToDate: el("summary-up-to-date"),
    toBeSynced: el("summary-to-be-synced"),
    unsyncable: el("summary-unsyncable"),
    attention: el("summary-attention"),
};
let repositories = [];
let selected = new Set();
let history = [];
let initialized = false;
let sessionGeneration = 0;
let activePreviewControllers = new Set();
let previewInFlight = false;
let backgroundScanActive = false;
let listError = "";
let syncInFlight = false;
let checkingSet = new Set();
let checkedCount = 0;
let previewTotal = 0;
let forkFlagErrors = [];
let operationLock = false;
let lastOperation = null;
let operationLockedNames = new Set();
let operationCounts = null;
let operationStatusText = "";
let snapshotSuppressed = false;
let authoritativeOperations = [];
let currentAccount = "";
let sessionExpired = false;
let reloadNote = "";
let resultsAt = 0; // When the last complete check or sync ended; 0 while the rows are not confirmed.
let scanStartedAt = 0; // When the listed forks started to be checked; 0 once every one of them is verified.
let syncResultPending = false; // A sync was sent and its result is not in the rows yet.

function isCurrent(gen) { return gen === sessionGeneration; }

function normalizeOperation(raw, source = "live") {
    const results = Array.isArray(raw && raw.results)
        ? raw.results.filter((r) => r && typeof r === "object" && typeof r.repository === "string" && r.repository.includes("/"))
            .map((r) => ({
                repository: r.repository,
                status: r.status || "unknown",
                message: typeof r.message === "string" ? r.message : "",
                ahead_by: Number.isInteger(r.ahead_by) ? r.ahead_by : null,
                behind_by: Number.isInteger(r.behind_by) ? r.behind_by : null,
                last_successful_sync: typeof r.last_successful_sync === "string" ? r.last_successful_sync : null,
            }))
        : [];
    const targets = Array.isArray(raw && raw.targets) && raw.targets.length
        ? raw.targets.filter((name) => typeof name === "string")
        : results.map((r) => r.repository);
    const countsBeforeRaw = raw && (raw.counts_before || raw.countsBefore);
    return {
        operationId: (raw && (raw.operation_id || raw.operationId)) || "",
        createdAt: (raw && (raw.created_at || raw.createdAt)) || new Date().toISOString(),
        targets,
        results,
        summary: (raw && raw.summary) || summarizeSyncResults(results),
        countsBefore: countsBeforeRaw && Number.isFinite(countsBeforeRaw.total) ? { ...countsBeforeRaw } : null,
        source: source === "restored" ? "restored" : "live",
    };
}

function lastOperationStorageKey(account = currentAccount) {
    if (typeof account !== "string" || !account.trim()) return "";
    return `${LAST_OPERATION_KEY_PREFIX}.${account.trim().toLowerCase()}`;
}

function saveLastOperation(operation, account = currentAccount) {
    const key = lastOperationStorageKey(account);
    if (!key) return;
    try {
        window.localStorage.setItem(key, JSON.stringify(operation));
    } catch {}
}

function loadLastOperation(account = currentAccount) {
    const key = lastOperationStorageKey(account);
    if (!key) return null;
    try {
        const raw = window.localStorage.getItem(key);
        return raw ? normalizeOperation(JSON.parse(raw), "restored") : null;
    } catch {
        return null;
    }
}

function selectionStorageKey(account = currentAccount) {
    if (typeof account !== "string" || !account.trim()) return "";
    return `${SELECTION_KEY_PREFIX}.${account.trim().toLowerCase()}`;
}

function saveSelection() {
    const key = selectionStorageKey();
    if (!key) return;
    try {
        window.sessionStorage.setItem(key, JSON.stringify([...selected]));
    } catch {}
}

function loadSelection() {
    const key = selectionStorageKey();
    if (!key) return new Set();
    try {
        const raw = window.sessionStorage.getItem(key);
        const names = raw ? JSON.parse(raw) : [];
        return new Set(Array.isArray(names) ? names.filter((name) => typeof name === "string" && name.includes("/")) : []);
    } catch {
        return new Set();
    }
}

function syncPreparingKey(account = currentAccount) {
    if (typeof account !== "string" || !account.trim()) return "";
    return `${SYNC_PREPARING_KEY_PREFIX}.${account.trim().toLowerCase()}`;
}

/** Remember that a sync is being prepared, so a reload can tell that it never started. */
function markSyncPreparing(preparing) {
    const key = syncPreparingKey();
    if (!key) return;
    try {
        if (preparing) window.sessionStorage.setItem(key, "1");
        else window.sessionStorage.removeItem(key);
    } catch {}
}

function wasSyncPreparing() {
    const key = syncPreparingKey();
    if (!key) return false;
    try { return window.sessionStorage.getItem(key) === "1"; } catch { return false; }
}

function dashboardSnapshotKey(account = currentAccount) {
    if (typeof account !== "string" || !account.trim()) return "";
    return `${DASHBOARD_SNAPSHOT_KEY_PREFIX}.${account.trim().toLowerCase()}`;
}

function clearDashboardSnapshot(account = currentAccount) {
    const key = dashboardSnapshotKey(account);
    if (!key) return;
    try { window.sessionStorage.removeItem(key); } catch {}
}

function saveDashboardSnapshot({ force = false } = {}) {
    const key = dashboardSnapshotKey();
    if (snapshotSuppressed || !key || repositories.length === 0) return;
    if (!force && (previewInFlight || backgroundScanActive || syncInFlight || operationLock || sessionExpired)) return;
    try {
        window.sessionStorage.setItem(key, JSON.stringify({
            account: currentAccount,
            savedAt: Date.now(),
            repositories,
            selected: [...selected],
            statusText: statusMessage ? statusMessage.textContent : "",
            statusClass: statusMessage ? statusMessage.className : "",
            lastOperation,
            operationCounts,
            operationStatusText,
            operationLockedNames: [...operationLockedNames],
            authoritativeOperations,
            history,
            checkedCount,
            previewTotal,
            resultsAt,
            scanStartedAt,
            syncResultPending,
            forkFlagErrors,
            listError,
            statusFilter: getFilterValue(),
            searchText: searchInput ? searchInput.value : "",
        }));
    } catch {}
}

function loadDashboardSnapshot(account = currentAccount) {
    const key = dashboardSnapshotKey(account);
    if (!key) return null;
    try {
        const raw = window.sessionStorage.getItem(key);
        if (!raw) return null;
        const snapshot = JSON.parse(raw);
        if (!snapshot || typeof snapshot.account !== "string") return null;
        if (snapshot.account.trim().toLowerCase() !== account.trim().toLowerCase()) return null;
        if (!Array.isArray(snapshot.repositories) || snapshot.repositories.length === 0) return null;
        return snapshot;
    } catch {
        return null;
    }
}

function restoreDashboardSnapshot(snapshot) {
    previewInFlight = false;
    backgroundScanActive = false;
    checkingSet = new Set();
    sessionExpired = false;
    listError = typeof snapshot.listError === "string" ? snapshot.listError : "";
    repositories = snapshot.repositories.filter((repo) => repo && typeof repo.repository === "string");
    selected = new Set((Array.isArray(snapshot.selected) ? snapshot.selected : []).filter((name) => typeof name === "string"));
    lastOperation = snapshot.lastOperation ? normalizeOperation(snapshot.lastOperation, "restored") : null;
    operationCounts = snapshot.operationCounts && Number.isFinite(snapshot.operationCounts.total)
        ? { ...snapshot.operationCounts }
        : null;
    operationStatusText = typeof snapshot.operationStatusText === "string" ? snapshot.operationStatusText : "";
    operationLockedNames = new Set(Array.isArray(snapshot.operationLockedNames) ? snapshot.operationLockedNames : []);
    authoritativeOperations = Array.isArray(snapshot.authoritativeOperations) ? snapshot.authoritativeOperations : [];
    history = Array.isArray(snapshot.history) ? snapshot.history : [];
    checkedCount = Number.isFinite(snapshot.checkedCount) ? snapshot.checkedCount : repositories.length;
    previewTotal = Number.isFinite(snapshot.previewTotal) ? snapshot.previewTotal : repositories.length;
    resultsAt = Number.isFinite(snapshot.resultsAt) ? snapshot.resultsAt : 0;
    scanStartedAt = Number.isFinite(snapshot.scanStartedAt) ? snapshot.scanStartedAt : 0;
    syncResultPending = !!snapshot.syncResultPending;
    forkFlagErrors = Array.isArray(snapshot.forkFlagErrors) ? snapshot.forkFlagErrors : [];
    if (statusMessage) {
        statusMessage.textContent = typeof snapshot.statusText === "string" ? snapshot.statusText : "";
        statusMessage.className = typeof snapshot.statusClass === "string" ? snapshot.statusClass : "";
    }
    if (filterSelect && typeof snapshot.statusFilter === "string"
        && filterOptions.some((option) => option.dataset.value === snapshot.statusFilter)) {
        setFilterValue(snapshot.statusFilter);
    }
    if (searchInput && typeof snapshot.searchText === "string") searchInput.value = snapshot.searchText;
    renderPreviewProgress(false);
    setBusyUI();
    updateStats();
    renderRepos();
    updateSelectionUI();
    renderHistory();
    if (lastOperation) {
        renderSyncProgress({
            total: lastOperation.results.length,
            processed: lastOperation.results.length,
            active: false,
            current: `Recorded at ${lastOperation.createdAt}`,
        });
    }
}

function applyOperation(raw, options = {}) {
    const opts = typeof options === "boolean" ? { persist: options, source: "live" } : (options || {});
    const source = opts.source === "restored" ? "restored" : "live";
    const persist = !!opts.persist;
    const restored = source === "restored";
    if (!raw || !Array.isArray(raw.results)) return;
    const next = normalizeOperation(raw, source);
    if (lastOperation && lastOperation.operationId && lastOperation.operationId !== next.operationId
        && lastOperation.createdAt > next.createdAt) return;
    if (!next.countsBefore && lastOperation && lastOperation.operationId === next.operationId) {
        next.countsBefore = lastOperation.countsBefore;
    }
    if (restored && lastOperation && lastOperation.operationId === next.operationId && lastOperation.source !== "restored") return;
    lastOperation = next;
    if (restored) {
        operationLockedNames = new Set();
        operationCounts = next.countsBefore
            ? operationCountsAfter(next.countsBefore, next.summary, next.results, next.createdAt)
            : null;
        operationStatusText = `Last recorded sync result: ${next.summary.success} synchronized, ${next.summary.failed} failed. Running fresh checks.`;
    } else {
        operationLockedNames = new Set(next.targets);
        const merged = mergeOperationResults(repositories, next.results, next.createdAt);
        repositories = merged.repositories;
        operationCounts = next.countsBefore
            ? operationCountsAfter(next.countsBefore, next.summary, next.results, next.createdAt)
            : null;
        operationStatusText = next.countsBefore
            ? `Last sync result: ${next.summary.success} synchronized, ${next.summary.failed} failed.`
            : "";
    }
    if (persist) saveLastOperation(lastOperation);
    renderSyncProgress({
        total: lastOperation.results.length,
        processed: lastOperation.results.length,
        active: false,
        current: `${restored ? "Recorded" : "Completed"} at ${lastOperation.createdAt}`,
    });
    updateStats();
    renderRepos();
    updateSelectionUI();
    renderHistory();
}

function setConnectionState(text, tone = "") {
    if (!connectionStatus) return;
    connectionStatus.textContent = text;
    connectionStatus.classList.remove("is-online", "is-error");
    if (tone) connectionStatus.classList.add(tone);
}

function setCounterText(node, value, loading = false) {
    if (!node) return;
    node.textContent = loading ? "CHECKING" : String(value);
    node.classList.toggle("is-loading", !!loading);
}

function renderFinalSummary(counts, statusText) {
    setCounterText(summaryEls.total, listError ? "—" : counts.total, false);
    setCounterText(summaryEls.upToDate, listError ? "—" : counts.up_to_date, false);
    setCounterText(summaryEls.toBeSynced, listError ? "—" : counts.to_be_synced, false);
    setCounterText(summaryEls.unsyncable, listError ? "—" : counts.unsyncable, false);
    if (summaryEls.status) summaryEls.status.textContent = statusText;
    const unexpected = getUnexpectedStates(repositories);
    const unverified = (counts.pending || 0) + (counts.check_errors || 0);
    const attention = [];
    if (listError) attention.push(listError);
    if (forkFlagErrors.length > 0) attention.push(`${forkFlagErrors.length} item(s) with missing/invalid fork flag excluded as data errors: ${forkFlagErrors.slice(0, 5).join(", ")}.`);
    if (counts.invalid_repositories > 0) attention.push(`${counts.invalid_repositories} fork row(s) with invalid repository name excluded.`);
    if (counts.duplicates > 0) attention.push(`${counts.duplicates} duplicate fork row(s) ignored.`);
    if (unverified > 0) attention.push(`${unverified} check(s) unverified; shown separately from verified counters.`);
    if (unexpected.length > 0) attention.push(`Unexpected or unclassified state(s): ${unexpected.join(", ")}. Excluded as unverified.`);
    if (summaryEls.attention) {
        summaryEls.attention.hidden = attention.length === 0;
        summaryEls.attention.textContent = attention.join(" ");
    }
}

function repoRowClass(repo, effective, checking) {
    if (checking) return "is-checking";
    if (repo && isCheckError(repo)) return "is-unverified";
    if (effective === "synced") return "is-up-to-date";
    if (effective === "behind") return "is-behind";
    if (effective === "ahead") return "is-ahead";
    if (effective === "diverged") return "is-diverged";
    if (effective === "pending") return "is-pending";
    return "is-unverified";
}

function abortActivePreview() {
    for (const c of activePreviewControllers) {
        try { c.abort(); } catch {}
    }
    activePreviewControllers.clear();
}

function invalidatePendingOperations() {
    sessionGeneration += 1;
    abortActivePreview();
    previewInFlight = false;
    backgroundScanActive = false;
    listError = "";
    syncInFlight = false;
    operationLock = false;
    checkingSet = new Set();
    if (typeof renderPreviewProgress === "function") {
        try { renderPreviewProgress(false); } catch {}
    }
    if (typeof renderSyncProgress === "function") {
        try { renderSyncProgress({ total: 0, processed: 0, active: false, current: "" }); } catch {}
    }
}

function setStatus(message, tone = "") {
    statusMessage.textContent = message;
    statusMessage.classList.remove("is-success", "is-warning", "is-error", "is-loading");
    if (tone === "success") statusMessage.classList.add("is-success");
    else if (tone === "warning") statusMessage.classList.add("is-warning");
    else if (tone === "error") statusMessage.classList.add("is-error");
    else if (tone === "loading") statusMessage.classList.add("is-loading");
}

function renderPreviewProgress(active) {
    const running = !!active && (previewInFlight || backgroundScanActive) && isCurrent(sessionGeneration);
    if (previewPanel) {
        previewPanel.hidden = !running;
        previewPanel.classList.toggle("is-active", running);
    }
    if (previewSpinner) previewSpinner.classList.toggle("is-stopped", !running);
    const loadingList = previewTotal === 0 && previewInFlight;
    const pendingCount = Math.max(0, previewTotal - checkedCount);
    if (previewLabel) previewLabel.textContent = loadingList ? "Loading fork list" : "Checking forks";
    if (previewCount) previewCount.textContent = loadingList ? "Loading fork list..." : `${checkedCount} / ${previewTotal} checked, ${pendingCount} pending`;
}

function handleCheckSessionExpired(gen) {
    if (!isCurrent(gen)) return;
    invalidatePendingOperations();
    markSyncPreparing(false);
    clearDashboardSnapshot();
    scanStartedAt = 0;
    sessionExpired = true;
    setConnectionState("GitHub Signed out", "is-error");
    setStatus("SESSION EXPIRED — PLEASE SIGN IN", "error");
    saveSelection();
    renderPreviewProgress(false);
    renderRepos();
    updateStats();
    setBusyUI();
    updateSelectionUI();
}

function finalizePreviewUi(gen) {
    if (!isCurrent(gen)) return;
    previewInFlight = false;
    backgroundScanActive = false;
    checkingSet = new Set();
    const finalized = finalizePreviewCounters({ checked: checkedCount, total: previewTotal });
    checkedCount = finalized.checked;
    setBusyUI();
    renderPreviewProgress(false);
    renderRepos();
    if (computeDashboardCounts(repositories).complete) {
        operationCounts = null;
        operationStatusText = "";
    }
    updateStats();
    updateSelectionUI();
    saveDashboardSnapshot();
}

function renderSyncProgress({ total = 0, processed = 0, active = false, current = "" } = {}) {
    const ui = getSyncProgressUiState({ inFlight: syncInFlight, active, total, processed });
    if (syncPanel) {
        syncPanel.hidden = !ui.visible;
        syncPanel.classList.toggle("is-active", ui.visible);
    }
    if (syncSpinner) syncSpinner.classList.toggle("is-stopped", ui.spinnerStopped);
    if (syncLabel) syncLabel.textContent = ui.label;
    if (syncCount) syncCount.textContent = `${ui.processed} / ${ui.total}`;
    if (syncCurrent) syncCurrent.textContent = current || (ui.visible ? "Processing selected repositories..." : (ui.total > 0 ? "Sync processing completed." : ""));
}

function setBusyUI() {
    const busy = syncInFlight || operationLock;
    if (switchAccountButton) switchAccountButton.disabled = busy;
    signoutButton.disabled = busy;
    if (busy) {
        syncButton.disabled = true;
        syncAllButton.disabled = true;
        if (refreshButton) refreshButton.disabled = true;
    }
}

function renderedHistoryEntries() {
    const entries = [];
    for (const operation of authoritativeOperations.slice(0, 1)) {
        for (const result of Array.isArray(operation.results) ? operation.results : []) {
            if (!result || typeof result.repository !== "string") continue;
            entries.push({
                repository: result.repository,
                status: result.status || "unknown",
                message: typeof result.message === "string" ? result.message : "",
                timestamp: operation.created_at,
            });
        }
    }
    return entries;
}

function renderHistory() {
    const authoritative = renderedHistoryEntries();
    if (authoritative.length > 0) {
        renderResults(authoritative, historyList);
        return;
    }
    if (lastOperation) {
        renderResults(lastOperation.results.map((r) => ({
            repository: r.repository,
            status: r.status,
            message: r.message,
            timestamp: "",
        })), historyList);
        return;
    }
    renderResults(history.slice(0, 1).map((h) => ({
        repository: h.time,
        status: h.summary,
        message: "",
        timestamp: "",
    })), historyList);
}

function syncableRepositories() {
    return repositories.filter((r) => isSelectableCandidate(r));
}

function confirmedRepositories() {
    return repositories.filter((r) => isSyncConfirmedRepository(r));
}

function updateSelectionUI() {
    const syncable = syncableRepositories();
    const allowed = new Set(syncable.map((r) => r.repository));
    const allowedSelection = new Set([...selected].filter((name) => allowed.has(name)));
    if (allowedSelection.size !== selected.size) {
        selected = allowedSelection;
        saveSelection();
    }
    const selectedSyncable = syncable.filter((r) => selected.has(r.repository)).length;
    const checksRunning = previewInFlight || backgroundScanActive;
    const idle = !syncInFlight && !operationLock && !checksRunning && !sessionExpired;
    syncButton.disabled = !idle || selectedSyncable === 0;
    if (syncButtonTitle) syncButtonTitle.textContent = selectedSyncable > 0 ? `SYNC CHOSEN (${selectedSyncable})` : "SYNC CHOSEN";
    syncAllButton.disabled = !idle || syncable.length === 0;
    if (refreshButton) refreshButton.disabled = !idle || !currentAccount;
    if (syncEligibleCount) {
        syncEligibleCount.textContent = syncable.length === 0
            ? "NO SELECTABLE FORKS"
            : `${syncable.length} SELECTABLE FORK${syncable.length === 1 ? "" : "S"}`;
    }
    syncButton.setAttribute("aria-label", `SYNC CHOSEN ${selectedSyncable} selected fork(s)`);
    syncAllButton.setAttribute("aria-label", `SYNC ALL ${syncable.length} eligible fork(s)`);
}

function resetDashboardState({ clearOperation = false } = {}) {
    repositories = [];
    selected = new Set();
    checkedCount = 0;
    previewTotal = 0;
    resultsAt = 0;
    scanStartedAt = 0;
    syncResultPending = false;
    previewInFlight = false;
    backgroundScanActive = false;
    listError = "";
    checkingSet = new Set();
    forkFlagErrors = [];
    operationLockedNames = new Set();
    operationCounts = null;
    operationStatusText = "";
    authoritativeOperations = [];
    if (clearOperation) {
        history = [];
        lastOperation = null;
        clearDashboardSnapshot();
        try {
            const key = lastOperationStorageKey();
            if (key) window.localStorage.removeItem(key);
            window.localStorage.removeItem("dreamerol.lastOperation");
        } catch {}
    }
    userName.textContent = "Loading...";
    userAvatar.hidden = true;
    userAvatar.removeAttribute("src");
    setConnectionState("Connecting...");
    renderPreviewProgress(false);
    renderSyncProgress({ total: 0, processed: 0, active: false, current: "" });
    if (syncPanel) syncPanel.hidden = true;
    updateStats();
    renderRepos();
    renderHistory();
    setBusyUI();
    updateSelectionUI();
}

function updateStats() {
    const liveCounts = computeDashboardCounts(repositories);
    const snapshotActive = operationCounts
        && (repositories.length === 0 || previewInFlight || backgroundScanActive);
    const counts = snapshotActive ? operationCounts : liveCounts;
    const unverified = (counts.pending || 0) + (counts.check_errors || 0);
    setCounterText(statsEls.total, listError ? "—" : counts.total, false);
    setCounterText(statsEls.upToDate, listError ? "—" : counts.up_to_date, false);
    setCounterText(statsEls.toBeSynced, listError ? "—" : counts.to_be_synced, false);
    setCounterText(statsEls.unsyncable, listError ? "—" : counts.unsyncable, false);
    if (statsEls.aheadNote) {
        statsEls.aheadNote.hidden = counts.ahead === 0;
        statsEls.aheadNote.textContent = counts.ahead > 0
            ? `${counts.ahead} AHEAD-only fork(s) included in UNSYNCABLE; not auto-synced.`
            : "";
    }
    const operationNote = lastOperation
        ? `; last sync ${lastOperation.summary.success} synchronized, ${lastOperation.summary.failed} failed`
        : "; no GitHub repositories were modified";
    let summaryText = "Checking starts automatically after sign-in.";
    if (listError) {
        summaryText = listError;
        setStatus(listError, "error");
    } else if ((previewInFlight || backgroundScanActive) && previewTotal > 0) {
        const pendingCount = Math.max(0, previewTotal - checkedCount);
        summaryText = `Checking forks: ${checkedCount} of ${previewTotal} complete, ${pendingCount} pending${operationNote}.`;
    } else if (previewInFlight) {
        summaryText = "Loading fork list — no repositories will be modified.";
    } else if (repositories.length) {
        summaryText = counts.complete
            ? `${counts.total} forks checked${operationNote}.`
            : `${counts.total} forks listed, ${unverified} check(s) unverified; verified counters shown separately${operationNote}.`;
    } else if (operationStatusText) {
        summaryText = operationStatusText;
    }
    renderFinalSummary(counts, summaryText);
}

function filteredRepos() {
    const q = (searchInput.value || "").toLowerCase();
    const f = getFilterValue();
    return sortReposForDisplay(repositories.filter((r) => {
        if (!r || r.fork !== true) return false;
        const matchesQ = !q || (r.repository || "").toLowerCase().includes(q);
        const c = effectiveCountClass(r);
        let matchesF = false;
        if (f === "all") matchesF = true;
        else if (f === "up-to-date") matchesF = c === "synced";
        else if (f === "to-be-synced") matchesF = c === "behind" && !isCheckError(r);
        else if (f === "unsyncable") matchesF = c === "diverged" || c === "ahead";
        else if (f === "ahead-only") matchesF = c === "ahead";
        return matchesQ && matchesF;
    }));
}

function githubLink(href, text) {
    const link = document.createElement("a");
    link.href = href;
    // Same tab, so the browser's Back button returns here; a new tab only while a sync is running.
    link.addEventListener("click", () => { link.target = syncInFlight || operationLock ? "_blank" : ""; });
    link.rel = "noopener noreferrer";
    link.textContent = text;
    return link;
}

function renderRepos() {
    repoList.replaceChildren();
    const checksRunning = previewInFlight || backgroundScanActive;
    const statusLabels = {
        "behind": "READY TO SYNC",
        "up-to-date": "UP TO DATE",
        "synced": "UP TO DATE",
        "ahead": "UNSYNCABLE",
        "diverged": "UNSYNCABLE",
        "error": "UNVERIFIED!!!",
        "conflict": "UNVERIFIED!!!",
        "unknown": "UNVERIFIED!!!",
        "pending": "PENDING",
        "skipped": "UNVERIFIED!!!",
    };
    for (const repo of filteredRepos()) {
        const li = document.createElement("li");
        const effective = effectiveCountClass(repo);
        const isChecking = (previewInFlight || backgroundScanActive) && checkingSet.has(repo.repository);
        const checkFailed = !isChecking && isCheckError(repo);
        const lastKnown = checkFailed && !!repo.preview_error && effective !== "error" && effective !== "unknown";
        const confirmedLabel = statusLabels[effective] || statusLabels[repo.status] || "PENDING";
        li.className = `repo-row ${repoRowClass(repo, effective, isChecking)}`;
        const selectCell = document.createElement("span");
        selectCell.className = "repo-select";
        let checkboxId = "";
        if (isSelectableCandidate(repo)) {
            const cb = document.createElement("input");
            cb.type = "checkbox";
            checkboxId = `sync-cb-${String(repo.repository || "").replace(/[^a-zA-Z0-9_-]/g, "_")}`;
            cb.id = checkboxId;
            cb.checked = selected.has(repo.repository);
            cb.disabled = checksRunning || syncInFlight || operationLock;
            if (syncInFlight || operationLock) cb.title = "Available after sync finishes.";
            else if (checksRunning) cb.title = "Available after checks finish.";
            cb.setAttribute("aria-label", `Select ${repo.repository} for SYNC`);
            cb.addEventListener("change", () => {
                if (syncInFlight || operationLock) return;
                if (cb.checked) selected.add(repo.repository); else selected.delete(repo.repository);
                saveSelection();
                updateSelectionUI();
                saveDashboardSnapshot();
            });
            selectCell.appendChild(cb);
        }
        li.appendChild(selectCell);
        const name = document.createElement(checkboxId ? "label" : "span");
        name.className = "repo-name";
        if (checkboxId) name.htmlFor = checkboxId;
        if (checkboxId && (checksRunning || syncInFlight || operationLock)) name.classList.add("is-disabled");
        name.textContent = repo.repository || "unknown";
        const status = document.createElement("span");
        status.className = "repo-status";
        if (isChecking) status.textContent = "CHECKING";
        else if (checkFailed) status.textContent = "UNVERIFIED!!!";
        else if (repo.check_status === "ok") status.textContent = confirmedLabel;
        else status.textContent = confirmedLabel;
        const hasOwnCommits = effective === "diverged" || effective === "ahead";
        if (checkFailed) status.title = lastKnown
            ? "The check did not finish. The numbers are from the last successful check."
            : "The check did not finish, so the state of this fork is not known.";
        else if (hasOwnCommits) status.title = "This fork has its own commits, so it is never synchronized automatically.";
        const meta = document.createElement("span");
        meta.className = "repo-meta";
        const deltas = [];
        if (Number.isInteger(repo.ahead_by)) deltas.push(`${repo.ahead_by} ahead`);
        if (Number.isInteger(repo.behind_by)) deltas.push(`${repo.behind_by} behind`);
        const messageText = !isChecking ? ((checkFailed && repo.preview_error) || repo.message || "") : "";
        meta.textContent = `${deltas.length ? `(${deltas.join(", ")})` : "—"}${messageText ? ` - ${messageText}` : ""}`;
        if (hasOwnCommits && !isChecking && String(repo.compare_url || "").startsWith("https://github.com/")) {
            const compare = githubLink(repo.compare_url, "Compare on GitHub");
            compare.className = "repo-compare";
            compare.setAttribute("aria-label", `Compare ${repo.repository} with the original on GitHub`);
            meta.appendChild(compare);
        }
        if (repo.check_status === "error" || repo.check_status === "timeout") {
            const retry = document.createElement("button");
            retry.type = "button";
            retry.className = "check-retry";
            retry.textContent = "Retry check";
            retry.addEventListener("click", () => retryCheck(repo.repository));
            meta.appendChild(retry);
        }
        const upstream = document.createElement("span");
        upstream.className = "repo-meta repo-upstream";
        const upstreamName = getUpstreamLabel(repo);
        if (/^[\w.-]+\/[\w.-]+$/.test(upstreamName)) {
            upstream.appendChild(githubLink(`https://github.com/${upstreamName}`, upstreamName));
        } else {
            upstream.textContent = upstreamName || "—";
        }
        const syncInfo = document.createElement("span");
        syncInfo.className = "repo-meta repo-last-sync";
        syncInfo.textContent = formatLastSync(repo.last_successful_sync);
        li.append(name, status, meta, upstream, syncInfo);
        repoList.appendChild(li);
    }
    updateSelectionUI();
}

function renderResults(results, target) {
    target.replaceChildren();
    for (const r of results || []) {
        const li = document.createElement("li");
        li.textContent = `${r.repository}: ${r.status}${r.message ? ` - ${r.message}` : ""} (${formatHistoryTimestamp(r.timestamp)})`;
        target.appendChild(li);
    }
}

function addHistory(entry) {
    history.unshift({ time: new Date().toLocaleTimeString(), ...entry });
    renderHistory();
}

async function ensureAuth(gen = sessionGeneration) {
    try {
        const data = await requestJson("/api/auth/status", { cache: "no-store" }, "Not signed in.");
        if (!isCurrent(gen)) return null;
        if (data.state !== "AUTHENTICATED") throw new Error("Not authenticated");
        currentAccount = typeof data.account === "string" ? data.account.trim() : "";
        userName.textContent = currentAccount || "unknown";
        setConnectionState("GitHub Connected", "is-online");
        if (data.avatar_url) {
            userAvatar.src = data.avatar_url;
            userAvatar.hidden = false;
        } else {
            userAvatar.hidden = true;
            userAvatar.removeAttribute("src");
        }
        return data;
    } catch {
        snapshotSuppressed = true;
        clearDashboardSnapshot();
        setConnectionState("GitHub Signed out", "is-error");
        if (isCurrent(gen)) window.location.assign(WELCOME_URL);
        return null;
    }
}

async function preview({ auto = false } = {}) {
    if (syncInFlight) return false;
    if (previewInFlight) return false;
    const gen = sessionGeneration;
    previewInFlight = true;
    backgroundScanActive = false;
    listError = "";
    abortActivePreview();
    checkedCount = 0;
    previewTotal = 0;
    resultsAt = 0;
    scanStartedAt = 0;
    syncResultPending = false;
    checkingSet = new Set();
    forkFlagErrors = [];
    if (repositories.length > 0) {
        const available = new Set(repositories.map((r) => r.repository));
        selected = new Set([...selected].filter((name) => available.has(name)));
    }
    setBusyUI();
    renderPreviewProgress(true);
    setStatus("Loading fork list — no repositories will be modified.", "loading");
    try {
        const listController = new AbortController();
        activePreviewControllers.add(listController);
        const listData = await requestJson(
            "/api/sync",
            { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true, mode: "list" }), signal: listController.signal },
            "Check failed.",
        );
        activePreviewControllers.delete(listController);
        if (!isCurrent(gen)) return false;

        const listRows = Array.isArray(listData.results) ? listData.results : [];
        forkFlagErrors = getForkFlagErrors(listRows);
        const listedRepositories = dedupeRepositoriesByName(
            listRows
                .filter((r) => r && r.fork === true && typeof r.repository === "string" && r.repository.includes("/"))
                .map((r) => ({
                    repository: r.repository,
                    status: "pending",
                    fork: r.fork,
                    ahead_by: r.ahead_by ?? null,
                    behind_by: r.behind_by ?? null,
                    message: r.message ?? null,
                    parent: r.parent ?? null,
                    upstream: r.upstream ?? null,
                    upstream_full_name: r.upstream_full_name ?? null,
                    compare_url: r.compare_url ?? null,
                    last_successful_sync: r.last_successful_sync ?? null,
                    check_status: "pending",
                }))
        );
    const applyRecordedOperation = !!(lastOperation && lastOperation.source !== "restored");
    repositories = mergeOperationResults(
        listedRepositories,
        applyRecordedOperation ? lastOperation.results : [],
        lastOperation ? lastOperation.createdAt : null
    ).repositories.filter((r) => r && r.fork === true);
        previewTotal = repositories.length;
        const resolvedNames = applyRecordedOperation
            ? new Set(lastOperation.results.map((r) => r.repository))
            : new Set();
        checkedCount = repositories.filter((r) => resolvedNames.has(r.repository)).length;
        checkingSet = new Set();
        if (listData.account) userName.textContent = listData.account;
        selected = new Set([...selected].filter((name) => repositories.some((r) => r.repository === name && isSelectableCandidate(r))));
        updateStats();
        renderRepos();
        updateSelectionUI();
        const selectableCount = repositories.filter((r) => isSelectableCandidate(r)).length;
        setStatus(`${selectableCount} fork(s) listed and selectable. Background checks continue — no repositories were modified.`, "loading");
        previewInFlight = false;
        backgroundScanActive = true;
        scanStartedAt = Date.now();
        renderPreviewProgress(true);
        void runBackgroundChecks(gen, auto);
        return true;
    } catch (e) {
        if (!isCurrent(gen)) return false;
        if (e && e.status === 401) { handleCheckSessionExpired(gen); return false; }
        listError = listErrorMessage(e);
        repositories = [];
        selected = new Set();
        previewTotal = 0;
        checkedCount = 0;
        checkingSet = new Set();
        updateStats();
        renderRepos();
        updateSelectionUI();
        renderPreviewProgress(false);
        setStatus(listError, "error");
        addHistory({ summary: `Check failed: ${listError}` });
        return false;
    } finally {
        if (previewInFlight) finalizePreviewUi(gen);
    }
}

async function refreshChecks() {
    if (syncInFlight || operationLock || previewInFlight || backgroundScanActive || sessionExpired) return;
    // Fresh GitHub data replaces the rows left by the last sync.
    operationLockedNames = new Set();
    reloadNote = "";
    if (lastOperation) lastOperation = { ...lastOperation, source: "restored" };
    await preview({ auto: false });
}

function lastSyncNote() {
    return lastOperation
        ? ` Last sync result: ${lastOperation.summary.success} synchronized, ${lastOperation.summary.failed} failed.`
        : " No repositories were modified.";
}

function isVerified(repo) { return repo.check_status === "ok" && !repo.preview_error; }

async function runBackgroundChecks(gen, auto = false) {
    const queue = repositories
        .filter((r) => r && typeof r.repository === "string" && !operationLockedNames.has(r.repository) && !isVerified(r))
        .map((r) => r.repository);
    const batches = [];
    for (let i = 0; i < queue.length; i += BATCH_CHECK_SIZE) {
        batches.push(queue.slice(i, i + BATCH_CHECK_SIZE));
    }

    async function checkBatch(names) {
        if (!isCurrent(gen) || !Array.isArray(names) || names.length === 0) return;
        const activeNames = names.filter((name) => !operationLockedNames.has(name));
        if (activeNames.length === 0) return;
        for (const name of activeNames) checkingSet.add(name);
        if (isCurrent(gen)) {
            updateStats();
            updateSelectionUI();
            renderPreviewProgress(true);
            renderRepos();
        }
        const controller = new AbortController();
        activePreviewControllers.add(controller);
        let timedOut = false;
        const timeoutId = setTimeout(() => { timedOut = true; controller.abort(); }, CHECK_TIMEOUT_MS * activeNames.length);
        try {
            const data = await requestJson(
                "/api/sync",
                { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true, mode: "check", repositories: activeNames }), signal: controller.signal },
                "Check failed.",
            );
            if (!isCurrent(gen)) return;
            const results = Array.isArray(data && data.results) ? data.results : [];
            const byName = new Map();
            for (const result of results) {
                if (result && typeof result.repository === "string" && !byName.has(result.repository)) byName.set(result.repository, result);
            }
            for (const name of activeNames) {
                if (operationLockedNames.has(name)) continue;
                const writeIndex = repositories.findIndex((r) => r && r.repository === name);
                if (writeIndex < 0) continue;
                const result = byName.get(name) || null;
                if (result) {
                    repositories[writeIndex] = mergePreviewResult(repositories[writeIndex], result, name);
                    if (repositories[writeIndex]) repositories[writeIndex].check_status = repositories[writeIndex].status === "error" ? "error" : "ok";
                } else {
                    repositories[writeIndex] = mergePreviewError(repositories[writeIndex], "No matching result returned.", name);
                    if (repositories[writeIndex]) repositories[writeIndex].check_status = "error";
                }
            }
        } catch (e) {
            if (e && e.name === "AbortError") {
                if (!timedOut || !isCurrent(gen)) return;
                for (const name of activeNames) {
                    if (operationLockedNames.has(name)) continue;
                    const writeIndex = repositories.findIndex((r) => r && r.repository === name);
                    if (writeIndex < 0) continue;
                    repositories[writeIndex] = mergePreviewError(repositories[writeIndex], "Check timeout", name);
                    if (repositories[writeIndex]) repositories[writeIndex].check_status = "timeout";
                }
                return;
            }
            if (!isCurrent(gen)) return;
            if (e && e.status === 401) { handleCheckSessionExpired(gen); return; }
            for (const name of activeNames) {
                if (operationLockedNames.has(name)) continue;
                const writeIndex = repositories.findIndex((r) => r && r.repository === name);
                if (writeIndex < 0) continue;
                repositories[writeIndex] = mergePreviewError(repositories[writeIndex], requestErrorMessage(e, "Check failed."), name);
                if (repositories[writeIndex]) repositories[writeIndex].check_status = "error";
            }
        } finally {
            clearTimeout(timeoutId);
            activePreviewControllers.delete(controller);
            if (!isCurrent(gen)) return;
            for (const name of activeNames) {
                checkingSet.delete(name);
                if (!operationLockedNames.has(name)) checkedCount += 1;
            }
            updateStats();
            updateSelectionUI();
            renderPreviewProgress(true);
            renderRepos();
        }
    }

    try {
        for (const batch of batches) {
            await checkBatch(batch);
            if (!isCurrent(gen)) return;
        }

        if (!isCurrent(gen)) return;
        if (syncInFlight || operationLock) return;
        const counts = computeDashboardCounts(repositories);
        const unverified = counts.pending + counts.check_errors;
        const dataErrors = counts.invalid_fork_flags + counts.invalid_repositories + counts.duplicates + forkFlagErrors.length;
        const needsAttention = counts.unsyncable > 0 || unverified > 0 || dataErrors > 0;
        const checkingIncomplete = unverified > 0 || checkedCount < previewTotal;
        const countSummary = checkingIncomplete
            ? `${counts.up_to_date} up to date, ${counts.to_be_synced} READY TO SYNC, ${counts.unsyncable} unsyncable, ${unverified} unverified`
            : `${counts.up_to_date} up to date, ${counts.to_be_synced} READY TO SYNC, ${counts.unsyncable} unsyncable`;
        if (!checkingIncomplete) {
            // The oldest answer counts: a check continued after a reload is not newer than its start.
            resultsAt = scanStartedAt || Date.now();
            scanStartedAt = 0;
        }
        const modificationNote = lastSyncNote();
        const reloadedNote = reloadNote ? ` ${reloadNote}` : "";
        setStatus(
            checkingIncomplete
                ? `Check incomplete: ${checkedCount} of ${previewTotal} complete, ${unverified} check(s) unverified; verified counters shown separately.${modificationNote}${reloadedNote}`
                : `Check complete: ${counts.total} forks checked.${modificationNote}${dataErrors > 0 ? ` ${dataErrors} data error(s) reported in the summary.` : ""}${reloadedNote}`,
            checkingIncomplete || needsAttention || reloadedNote ? "warning" : ""
        );
        addHistory({
            summary: `${checkingIncomplete ? "Check incomplete" : (auto ? "Automatic check" : "Check")}: ${checkedCount}/${previewTotal} complete, ${counts.total} forks, ${countSummary}${dataErrors > 0 ? `, ${dataErrors} data error(s)` : ""}`,
        });
    } finally {
        if (syncInFlight || operationLock) {
            if (isCurrent(gen)) {
                backgroundScanActive = false;
                checkingSet = new Set();
            }
        } else {
            finalizePreviewUi(gen);
        }
    }
}

async function preflightSelected(names, onProgress) {
    const gen = sessionGeneration;
    const requested = Array.isArray(names) ? names.filter((name) => typeof name === "string" && name) : [];
    const total = requested.length;
    const outcomesByName = new Map();
    let completed = 0;

    const reportProgress = (currentName) => {
        if (typeof onProgress === "function") {
            onProgress({ completed, total, current: currentName || "" });
        }
    };

    const classifyPreflightError = (e, fallbackMessage) => {
        const message = requestErrorMessage(e, fallbackMessage || "Check failed.");
        const timeout = e && (e.kind === "timeout" || e.name === "AbortError");
        const staleSelection = e && e.status === 400 && /no longer an available fork|preview again/i.test(message);
        if (staleSelection) {
            return { kind: "stale", message: `Safety rejection (stale selection): ${message}` };
        }
        if (timeout) {
            return { kind: "timeout", message: `Network/timeout error: ${message}` };
        }
        return { kind: "network", message: `GitHub API/network error: ${message}` };
    };

    const markError = (name, message, kind) => {
        const writeIndex = repositories.findIndex((r) => r.repository === name);
        if (writeIndex < 0) {
            outcomesByName.set(name, { name, ok: false, message: message || "Repository is not available.", kind: kind || "error" });
            return;
        }
        const safeMessage = message || "Check failed.";
        repositories[writeIndex] = mergePreviewError(repositories[writeIndex], safeMessage, name);
        repositories[writeIndex].check_status = kind === "timeout" ? "timeout" : "error";
        outcomesByName.set(name, { name, ok: false, message: safeMessage, kind: kind || "error" });
    };

    reportProgress("");

    const toCheck = [];
    for (const name of requested) {
        if (repositories.findIndex((r) => r.repository === name) < 0) {
            outcomesByName.set(name, { name, ok: false, message: "Repository is not available." });
            completed += 1;
            reportProgress(name);
        } else if (operationLockedNames.has(name)) {
            outcomesByName.set(name, { name, ok: false, message: "Locked by a completed operation." });
            completed += 1;
            reportProgress(name);
        } else {
            toCheck.push(name);
        }
    }

    const runOne = async (name) => {
        if (!isCurrent(gen)) return { name, ok: false, message: "Session changed." };
        const writeIndex = repositories.findIndex((r) => r.repository === name);
        if (writeIndex < 0) return { name, ok: false, message: "Repository is not available." };
        const controller = new AbortController();
        const timeoutId = setTimeout(() => { controller.abort(); }, PREFLIGHT_TIMEOUT_MS);
        try {
            const data = await requestJson(
                "/api/sync",
                { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true, repositories: [name] }), signal: controller.signal },
                "Check failed.",
            );
            if (!isCurrent(gen)) return { name, ok: false, message: "Session changed." };
            const indexNow = repositories.findIndex((r) => r.repository === name);
            if (indexNow < 0) return { name, ok: false, message: "Repository is not available." };
            const res = (data.results && data.results[0]) ? data.results[0] : null;
            repositories[indexNow] = mergePreviewResult(repositories[indexNow], res, name);
            const isError = repositories[indexNow].status === "error";
            repositories[indexNow].check_status = isError ? "error" : "ok";
            return {
                name,
                ok: !isError && isSyncConfirmedRepository(repositories[indexNow]),
                message: repositories[indexNow].message || (isError ? "Check failed." : "Safety check passed."),
            };
        } catch (e) {
            if (e && e.status === 401) handleCheckSessionExpired(gen);
            if (!isCurrent(gen)) return { name, ok: false, message: "Session changed." };
            const classified = classifyPreflightError(e, "Check failed.");
            const indexNow = repositories.findIndex((r) => r.repository === name);
            if (indexNow < 0) return { name, ok: false, message: classified.message, kind: classified.kind };
            repositories[indexNow] = mergePreviewError(repositories[indexNow], classified.message, name);
            repositories[indexNow].check_status = classified.kind === "timeout" ? "timeout" : "error";
            return { name, ok: false, message: classified.message, kind: classified.kind };
        } finally {
            clearTimeout(timeoutId);
        }
    };

    for (let i = 0; i < toCheck.length; i += BATCH_CHECK_SIZE) {
        const batch = toCheck.slice(i, i + BATCH_CHECK_SIZE);
        const controller = new AbortController();
        const timeoutId = setTimeout(() => { controller.abort(); }, PREFLIGHT_TIMEOUT_MS);
        try {
            const data = await requestJson(
                "/api/sync",
                { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: true, repositories: batch }), signal: controller.signal },
                "Check failed.",
            );
            if (!isCurrent(gen)) return requested.map((n) => ({ name: n, ok: false, message: "Session changed." }));
            const results = Array.isArray(data && data.results) ? data.results : [];
            const resultByName = new Map();
            for (const res of results) {
                if (res && typeof res.repository === "string") resultByName.set(res.repository, res);
            }
            for (const name of batch) {
                const writeIndex = repositories.findIndex((r) => r.repository === name);
                if (writeIndex < 0) {
                    outcomesByName.set(name, { name, ok: false, message: "Repository is not available." });
                    continue;
                }
                const res = resultByName.get(name) || null;
                if (!res) {
                    markError(name, "Safety check did not return a result for this repository.");
                    continue;
                }
                repositories[writeIndex] = mergePreviewResult(repositories[writeIndex], res, name);
                const isError = repositories[writeIndex].status === "error";
                const safetyRejected = isError && /no longer an available fork|preview again|not a fork|safety|unsafe|blocked|conflict|different repository|owner mismatch/i.test(String(repositories[writeIndex].message || ""));
                repositories[writeIndex].check_status = isError ? "error" : "ok";
                outcomesByName.set(name, {
                    name,
                    ok: !isError && isSyncConfirmedRepository(repositories[writeIndex]),
                    kind: isError ? (safetyRejected ? "safety" : "error") : "ok",
                    message: repositories[writeIndex].message || (isError ? "Safety rejection: repository cannot be synced safely." : "Safety check passed."),
                });
            }
            completed += batch.length;
            updateStats();
            renderRepos();
            updateSelectionUI();
            reportProgress(`${completed} checked`);
        } catch (e) {
            if (e && e.status === 401) handleCheckSessionExpired(gen);
            if (!isCurrent(gen)) return requested.map((n) => ({ name: n, ok: false, message: "Session changed." }));
            const classified = classifyPreflightError(e, "Check failed.");
            const staleSelection = classified.kind === "stale";
            if (staleSelection && batch.length > 1) {
                for (const name of batch) {
                    const outcome = await runOne(name);
                    outcomesByName.set(name, outcome);
                    completed += 1;
                    updateStats();
                    renderRepos();
                    updateSelectionUI();
                    reportProgress(name);
                    if (!isCurrent(gen)) return requested.map((n) => ({ name: n, ok: false, message: "Session changed." }));
                }
            } else {
                for (const name of batch) markError(name, classified.message, classified.kind);
                completed += batch.length;
                updateStats();
                renderRepos();
                updateSelectionUI();
                reportProgress(classified.kind === "timeout" ? "network/timeout" : (classified.kind === "stale" ? "stale selection" : "api/network error"));
            }
        } finally {
            clearTimeout(timeoutId);
        }
    }
    if (toCheck.length === 0) {
        updateStats();
        renderRepos();
        updateSelectionUI();
        reportProgress("");
    }

    return requested.map((name) => outcomesByName.get(name) || { name, ok: false, message: "Check failed." });
}

async function retryCheck(name) {
    if (syncInFlight || operationLock) return;
    const repo = repositories.find((r) => r.repository === name);
    if (!repo) return;
    // The lock only keeps older checks from overwriting a sync result.
    operationLockedNames.delete(name);
    repo.check_status = "running";
    renderRepos();
    await preflightSelected([name]);
    saveDashboardSnapshot();
}

/** Read the real state of forks whose sync failed, so each one stays in a counter. */
async function recheckFailedForks(gen, results) {
    const failures = new Map(results
        .filter((r) => r && ["error", "conflict", "ambiguous"].includes(r.status))
        .map((r) => [r.repository, `Last sync failed: ${r.message || "unknown reason"}`]));
    if (failures.size === 0) return;
    for (const name of failures.keys()) operationLockedNames.delete(name);
    await preflightSelected([...failures.keys()]);
    if (!isCurrent(gen)) return;
    repositories = repositories.map((repo) => {
        const message = failures.get(repo.repository);
        if (!message) return repo;
        if (isCheckError(repo)) return { ...repo, message, preview_error: message };
        return repo.status === "behind" ? { ...repo, message } : repo;
    });
    updateStats();
    renderRepos();
}

let confirmFocusRestore = null;

function closeSyncConfirmModal() {
    if (syncConfirmModal) {
        syncConfirmModal.hidden = true;
    }
    if (confirmFocusRestore && typeof confirmFocusRestore.focus === "function") {
        confirmFocusRestore.focus();
    }
    confirmFocusRestore = null;
}

function requestSyncConfirmation(message, trigger) {
    const confirmation = createSyncConfirmation();
    const { opened, decision } = confirmation.open();
    if (!opened) {
        return { confirmation, decision: Promise.resolve(false) };
    }
    if (!syncConfirmModal || !syncConfirmMessage || !syncConfirmConfirm || !syncConfirmCancel) {
        confirmation.cancel();
        return { confirmation, decision };
    }

    confirmFocusRestore = trigger instanceof HTMLElement
        ? trigger
        : (document.activeElement instanceof HTMLElement ? document.activeElement : null);
    syncConfirmMessage.textContent = message || "";

    const onConfirm = () => finish(true);
    const onCancel = () => finish(false);
    const onKeydown = (event) => {
        if (event.key === "Escape") {
            event.preventDefault();
            finish(false);
        }
    };
    function finish(confirmed) {
        syncConfirmConfirm.removeEventListener("click", onConfirm);
        syncConfirmCancel.removeEventListener("click", onCancel);
        if (syncConfirmBackdrop) {
            syncConfirmBackdrop.removeEventListener("click", onCancel);
        }
        document.removeEventListener("keydown", onKeydown, true);
        if (confirmed) {
            confirmation.confirm();
        } else {
            confirmation.cancel();
        }
        closeSyncConfirmModal();
    }

    syncConfirmConfirm.addEventListener("click", onConfirm);
    syncConfirmCancel.addEventListener("click", onCancel);
    if (syncConfirmBackdrop) {
        syncConfirmBackdrop.addEventListener("click", onCancel);
    }
    document.addEventListener("keydown", onKeydown, true);

    syncConfirmModal.hidden = false;
    syncConfirmConfirm.focus();

    return { confirmation, decision };
}

async function runSync(mode) {
    if (syncInFlight || operationLock) return;
    const gen = sessionGeneration;
    let runningElsewhere = false;
    reloadNote = "";
    operationCounts = null;
    operationStatusText = "";
    operationLock = true;
    setBusyUI();
    updateSelectionUI();
    renderRepos();
    try {
        const syncable = syncableRepositories();
        const requested = mode === "all"
            ? syncable.map((r) => r.repository)
            : Array.from(selected).filter((name) => syncable.some((r) => r.repository === name));
        if (requested.length === 0) {
            setStatus(mode === "all"
                ? "No READY TO SYNC forks are available. UNSYNCABLE forks cannot be auto-synced."
                : "Select at least one READY TO SYNC fork. UNSYNCABLE forks cannot be auto-synced.", "warning");
            return;
        }
        const trigger = mode === "all" ? syncAllButton : syncButton;
    const confirmMessage = mode === "all"
        ? `You are about to synchronize all ${requested.length} eligible fork repositories.\n\nThis will update each fork from its upstream repository.\n\nProceed with synchronization?`
        : `You are about to synchronize ${requested.length} selected eligible fork repositories.\n\nThis will update each fork from its upstream repository.\n\nProceed with synchronization?`;
        const { confirmation, decision } = requestSyncConfirmation(confirmMessage, trigger);
        const confirmed = await decision;
        if (!confirmed) return;
        markSyncPreparing(true);
        setStatus(`PREPARING SYNC... Safety check: 0/${requested.length} repositories.`, "loading");
        renderSyncProgress({ total: requested.length, processed: 0, active: true, current: `Safety check 0/${requested.length}: preparing...` });
        const preflight = await preflightSelected(requested, ({ completed, total, current }) => {
            if (!isCurrent(gen)) return;
            const safeTotal = Number.isFinite(total) ? total : requested.length;
            const safeCompleted = Number.isFinite(completed) ? completed : 0;
            const suffix = current ? ` Current: ${current}` : "";
            setStatus(`PREPARING SYNC... Safety check: ${safeCompleted}/${safeTotal} repositories.${suffix}`, "loading");
            renderSyncProgress({
                total: safeTotal,
                processed: safeCompleted,
                active: true,
                current: `Safety check ${safeCompleted}/${safeTotal}${current ? `: ${current}` : "..."}`,
            });
        });
        if (!isCurrent(gen)) {
            if (sessionExpired) setStatus("SESSION EXPIRED — PLEASE SIGN IN. Nothing was synchronized.", "error");
            return;
        }
        const failed = preflight.filter((item) => !item.ok);
        const repos = preflight.filter((item) => item.ok).map((item) => item.name);
        if (repos.length === 0) {
            renderSyncProgress({ total: 0, processed: 0, active: false, current: "" });
            const rejected = failed.filter((item) => item.kind === "safety" || item.kind === "stale").length;
            const network = failed.filter((item) => item.kind === "timeout" || item.kind === "network" || item.kind === "error").length;
            const parts = [];
            if (rejected > 0) parts.push(`${rejected} safety/stale rejection(s)`);
            if (network > 0) parts.push(`${network} API/network/timeout check failure(s)`);
            const prefix = parts.length ? `No selected repository passed the final safety check (${parts.join(", ")}).` : "No selected repository passed the final safety check.";
            setStatus(`${prefix} ${failed.map((item) => `${item.name}: ${item.message}`).join("; ")}`, "error");
            return;
        }
        const excludedNote = failed.length > 0
            ? ` Excluded before sync: ${failed.map((item) => `${item.name} [${item.kind || "error"}]`).join(", ")}.`
            : "";
        syncInFlight = true;
        setBusyUI();
        updateSelectionUI();
        renderRepos();
        renderSyncProgress({ total: repos.length, processed: 0, active: true, current: mode === "all"
            ? `Processing all eligible forks (0 of ${repos.length})...`
            : `Processing selected forks (0 of ${repos.length})...` });
        setStatus((mode === "all"
            ? `SYNC IN PROGRESS... SYNC ALL: ${repos.length} eligible fork(s).`
            : `SYNC IN PROGRESS... SYNC CHOSEN: ${repos.length} selected fork(s).`) + excludedNote, "loading");
        const countsBefore = computeDashboardCounts(repositories);
        markSyncPreparing(false);
        scanStartedAt = 0;
        syncResultPending = true;
        const submission = await confirmation.submit(() => requestJson("/api/sync", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dry_run: false, confirmation: "SYNC", repositories: repos }) }, "Sync failed."));
        if (!submission.submitted) return;
        const data = submission.result;
        if (!isCurrent(gen)) return;
        if (lastOperation && data.operation_id && lastOperation.operationId === data.operation_id) return;
        const results = data.results || [];
        applyOperation({
            operation_id: data.operation_id || "",
            created_at: new Date().toISOString(),
            targets: repos,
            results,
            counts_before: countsBefore,
        }, true);
        const summary = lastOperation.summary;
        const action = mode === "all" ? "SYNC ALL" : "SYNC CHOSEN";
        const historySummary = `${action}: ${summary.success} synchronized, ${summary.skipped} skipped, ${summary.failed} failed, ${summary.manual} need attention`;
        addHistory({ summary: historySummary });
        await recheckFailedForks(gen, results);
        if (!isCurrent(gen)) return;
        syncResultPending = false;
        resultsAt = Date.now();
        if (data.history_saved === false) {
            authoritativeOperations = [];
            renderHistory();
            setStatus(`${historySummary}. The sync history file could not be saved.`, summary.failed > 0 ? "error" : "warning");
            return;
        }
        await restoreAuthoritativeOperation(gen);
        setStatus(`${historySummary}.`, summary.failed > 0 ? "error" : "success");
    } catch (e) {
        if (!isCurrent(gen)) return;
        if (e && e.status === 401) { window.location.assign(WELCOME_URL); return; }
        // Another tab started a sync, or the connection broke while the server keeps working.
        runningElsewhere = !!e && (e.status === 409 || (e.kind === "network" && await isSyncRunning()));
        if (!runningElsewhere && isCurrent(gen)) {
            const reason = (e && e.message) || "error";
            setStatus(`Sync failed: ${reason.replace(/\.$/, "")}. No UNSYNCABLE forks were auto-synced.`, "error");
            addHistory({ summary: `Sync failed: ${reason}` });
        }
    } finally {
        if (isCurrent(gen)) {
            syncInFlight = false;
            operationLock = false;
            markSyncPreparing(false);
            setBusyUI();
            renderRepos();
            updateSelectionUI();
            saveDashboardSnapshot();
            renderSyncProgress({ total: 0, processed: 0, active: false, current: "" });
        }
    }
    if (runningElsewhere && isCurrent(gen)) await initDashboard({ force: true });
}

function runningSyncOf(data) {
    const running = data && data.active_sync;
    return running && typeof running.operation_id === "string" ? running : null;
}

async function isSyncRunning() {
    try {
        return !!runningSyncOf(await requestJson("/api/history", { cache: "no-store" }, "History unavailable."));
    } catch {
        return false;
    }
}

/** Show a sync that the server is still working on, until its result is saved. */
async function followRunningSync(gen, running) {
    const operationId = running.operation_id;
    let offline = false;
    syncInFlight = true;
    syncResultPending = true;
    setBusyUI();
    renderRepos();
    try {
        while (running && running.operation_id === operationId) {
            const total = Number.isInteger(running.total) ? running.total : 0;
            const processed = Number.isInteger(running.processed) ? running.processed : 0;
            renderSyncProgress({ total, processed, active: true, current: `Processing forks (${processed} of ${total})...` });
            if (offline) setStatus("Could not reach the server. Trying again...", "warning");
            else setStatus(`SYNC IN PROGRESS... ${processed} of ${total} fork(s) processed. The result will appear here.`, "loading");
            await new Promise((resolve) => setTimeout(resolve, SYNC_POLL_MS));
            if (!isCurrent(gen)) return;
            try {
                running = runningSyncOf(await requestJson("/api/history", { cache: "no-store" }, "History unavailable."));
                offline = false;
            } catch (e) {
                if (!isCurrent(gen)) return;
                if (e && e.status === 401) { window.location.assign(WELCOME_URL); return; }
                offline = true;
            }
            if (!isCurrent(gen)) return;
        }
        await restoreAuthoritativeOperation(gen);
        if (isCurrent(gen) && !authoritativeOperations.some((op) => op.operation_id === operationId)) {
            reloadNote = "The last synchronization ended without a saved result; the statuses above are fresh from GitHub.";
        }
    } finally {
        if (isCurrent(gen)) {
            syncInFlight = false;
            setBusyUI();
            updateSelectionUI();
            renderSyncProgress({ total: 0, processed: 0, active: false, current: "" });
        }
    }
}

async function restoreAuthoritativeOperation(gen) {
    const expectedAccount = currentAccount;
    let running = null;
    try {
        const data = await requestJson("/api/history", { cache: "no-store" }, "History unavailable.");
        if (!isCurrent(gen) || currentAccount !== expectedAccount) return null;
        if (data && typeof data.account === "string" && currentAccount && data.account.toLowerCase() !== currentAccount.toLowerCase()) return null;
        running = runningSyncOf(data);
        if (!Array.isArray(data.operations) || data.operations.length === 0) return running;
        authoritativeOperations = data.operations.filter((op) => op && typeof op === "object");
        renderHistory();
        const latest = authoritativeOperations.find((op) => typeof op.operation_id === "string");
        if (!latest) return running;
        if (lastOperation && lastOperation.operationId === latest.operation_id && lastOperation.source !== "restored") return running;
        applyOperation(latest, { persist: true, source: "restored" });
    } catch {}
    return running;
}

/**
 * After a page reload, show the saved rows together with the sync results that
 * arrived since. Returns false when GitHub has to be asked again: the rows are
 * old or incomplete, or a sync ended without a saved result.
 */
async function keepSavedResults(gen, knownOperation) {
    if (!resultsAt) return false;
    const knownId = knownOperation ? knownOperation.operationId : "";
    const since = Math.max(resultsAt, (knownOperation && Date.parse(knownOperation.createdAt)) || 0);
    // The server saves whole seconds, newest first.
    const newer = authoritativeOperations
        .filter((op) => op.operation_id !== knownId && Array.isArray(op.results)
            && Date.parse(op.created_at) >= Math.floor(since / 1000) * 1000)
        .reverse();
    const latest = newer[newer.length - 1];
    if (syncResultPending && !latest) return false;
    const savedAt = syncResultPending ? Date.parse(latest.created_at) : resultsAt;
    if (Date.now() - savedAt >= SAVED_RESULTS_MS) return false;

    for (const op of newer) repositories = mergeOperationResults(repositories, op.results, op.created_at).repositories;
    operationCounts = null;
    operationStatusText = "";
    if (latest) {
        operationLock = true;
        setBusyUI();
        try {
            await recheckFailedForks(gen, latest.results);
        } finally {
            if (isCurrent(gen)) operationLock = false;
        }
        if (!isCurrent(gen)) return true;
        resultsAt = Date.now();
    }
    syncResultPending = false;
    setBusyUI();
    updateStats();
    renderRepos();
    updateSelectionUI();
    setStatus(
        `Saved results from ${formatHistoryTimestamp(new Date(resultsAt).toISOString())}: ${computeDashboardCounts(repositories).total} forks.${lastSyncNote()} Press REFRESH to check GitHub again.${reloadNote ? ` ${reloadNote}` : ""}`,
        reloadNote ? "warning" : "",
    );
    saveDashboardSnapshot();
    return true;
}

/**
 * Continue a check that a page reload interrupted: only the forks without an
 * answer are read from GitHub. Returns false when all of them must be checked.
 */
function continueCheck(gen) {
    if (!scanStartedAt || syncResultPending || Date.now() - scanStartedAt >= SAVED_RESULTS_MS) return false;
    // A sync since then may have changed forks that were already checked.
    if (authoritativeOperations.some((op) => Date.parse(op.created_at) >= Math.floor(scanStartedAt / 1000) * 1000)) return false;
    repositories = repositories.map((repo) => (isVerified(repo) ? repo : { ...repo, check_status: "pending" }));
    previewTotal = repositories.length;
    checkedCount = repositories.filter(isVerified).length;
    backgroundScanActive = true;
    setStatus(`Continuing the check: ${checkedCount} of ${previewTotal} forks are already checked. No repositories will be modified.`, "loading");
    renderPreviewProgress(true);
    updateStats();
    renderRepos();
    void runBackgroundChecks(gen, true);
    return true;
}

async function initDashboard({ force = false } = {}) {
    if (syncInFlight || operationLock) return;
    if (previewInFlight && !force) return;
    if (initialized && !force) return;
    if (force) invalidatePendingOperations();
    initialized = true;
    const gen = sessionGeneration;
    resetDashboardState();
    setConnectionState("Connecting...");
    setStatus("Restoring session...", "loading");
    const auth = await ensureAuth(gen);
    if (!auth || !isCurrent(gen)) {
        if (isCurrent(gen)) {
            renderPreviewProgress(false);
            setBusyUI();
            updateSelectionUI();
        }
        return;
    }
    sessionExpired = false;
    snapshotSuppressed = false;
    const storedOperation = loadLastOperation(currentAccount);
    const savedSnapshot = loadDashboardSnapshot(currentAccount);
    const snapshotOperationId = savedSnapshot && savedSnapshot.lastOperation
        ? (savedSnapshot.lastOperation.operationId || savedSnapshot.lastOperation.operation_id || "")
        : "";
    const storedOperationId = storedOperation ? storedOperation.operationId : "";
    let restoredSnapshot = false;
    if (savedSnapshot && snapshotOperationId === storedOperationId) {
        const snapshotComplete = !Number.isFinite(savedSnapshot.checkedCount)
            || !Number.isFinite(savedSnapshot.previewTotal)
            || savedSnapshot.checkedCount >= savedSnapshot.previewTotal;
        if (snapshotComplete || savedSnapshot.scanStartedAt) {
            // Show the saved rows at once; the checks below replace them.
            restoreDashboardSnapshot(savedSnapshot);
            operationLockedNames = new Set();
            restoredSnapshot = true;
        }
    }
    clearDashboardSnapshot();
    if (!restoredSnapshot) {
        selected = loadSelection();
        applyOperation(storedOperation, { source: "restored" });
    }
    const knownOperation = lastOperation;
    const running = await restoreAuthoritativeOperation(gen);
    if (syncInFlight || operationLock) return;
    if (!isCurrent(gen)) return;
    reloadNote = "";
    if (running) await followRunningSync(gen, running);
    else if (wasSyncPreparing()) reloadNote = "The page was reloaded during the safety check, so the synchronization did not start. Start it again.";
    markSyncPreparing(false);
    if (!isCurrent(gen)) return;
    if (restoredSnapshot && (await keepSavedResults(gen, knownOperation) || continueCheck(gen))) return;
    await preview({ auto: true });
}

function toWelcome() {
    snapshotSuppressed = true;
    invalidatePendingOperations();
    initialized = false;
    resetDashboardState({ clearOperation: true });
    currentAccount = "";
    window.location.assign(WELCOME_URL);
}

signoutButton.addEventListener("click", async () => {
    invalidatePendingOperations();
    try { await requestJson("/api/auth/logout", { method: "POST" }, "Sign out failed."); } catch {}
    toWelcome();
});

if (switchAccountButton) {
    switchAccountButton.addEventListener("click", async () => {
        switchAccountButton.disabled = true;
        setStatus("Switching account...", "loading");
        invalidatePendingOperations();
        initialized = false;
        resetDashboardState({ clearOperation: true });
        currentAccount = "";
        try { await requestJson("/api/auth/switch", { method: "POST" }, "Switch account failed."); } catch {}
        toWelcome();
    });
}

syncButton.addEventListener("click", () => runSync("chosen"));
syncAllButton.addEventListener("click", () => runSync("all"));
if (refreshButton) refreshButton.addEventListener("click", () => { void refreshChecks(); });
searchInput.addEventListener("input", () => { renderRepos(); saveDashboardSnapshot(); });
if (filterTrigger && filterMenu) {
    filterTrigger.addEventListener("click", () => {
        if (filterMenu.hidden) openFilterMenu();
        else closeFilterMenu();
    });
    filterTrigger.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openFilterMenu();
        } else if (e.key === "Escape") {
            closeFilterMenu({ focusTrigger: true });
        }
    });
    filterMenu.addEventListener("keydown", (e) => {
        if (e.key === "Escape") {
            e.preventDefault();
            closeFilterMenu({ focusTrigger: true });
        } else if (e.key === "ArrowDown") {
            e.preventDefault();
            moveFilterFocus(1);
        } else if (e.key === "ArrowUp") {
            e.preventDefault();
            moveFilterFocus(-1);
        } else if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            const active = document.activeElement;
            if (active && active.dataset && active.dataset.value) {
                setFilterValue(active.dataset.value, { emit: true });
                closeFilterMenu({ focusTrigger: true });
            }
        } else if (e.key === "Tab") {
            closeFilterMenu();
        }
    });
    filterOptions.forEach((option) => {
        option.addEventListener("click", () => {
            setFilterValue(option.dataset.value || "all", { emit: true });
            closeFilterMenu({ focusTrigger: true });
        });
    });
    document.addEventListener("click", (e) => {
        if (filterMenu.hidden) return;
        if (filterSelect && filterSelect.contains(e.target)) return;
        closeFilterMenu();
    });
}
setFilterValue(getFilterValue());
function handlePageShowRestore(event) {
    if (!event.persisted || syncInFlight || operationLock) return;
    if (initialized && !previewInFlight && !backgroundScanActive) {
        renderPreviewProgress(false);
        updateStats();
        renderRepos();
        updateSelectionUI();
        return;
    }
    if (previewInFlight || backgroundScanActive) {
        renderPreviewProgress(true);
        updateStats();
        renderRepos();
        updateSelectionUI();
        return;
    }
    invalidatePendingOperations();
    initDashboard({ force: true });
}

window.addEventListener("pageshow", handlePageShowRestore);
window.addEventListener("pagehide", () => saveDashboardSnapshot({ force: true }));

initDashboard();
