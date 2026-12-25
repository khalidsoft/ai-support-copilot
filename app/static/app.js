const incidentList = document.querySelector("#incident-list");
const historyFeedback = document.querySelector("#history-feedback");
const analyzeFeedback = document.querySelector("#analyze-feedback");
const analysisResult = document.querySelector("#analysis-result");
const analyzeForm = document.querySelector("#analyze-form");
const descriptionInput = document.querySelector("#incident-description");
const logFilenameInput = document.querySelector("#log-filename");
const analyzeButton = document.querySelector("#analyze-button");
const connectionPanel = document.querySelector("#connection-panel");
const authMessage = document.querySelector("#auth-message");
const roleSummary = document.querySelector("#role-summary");
const identitySummary = document.querySelector("#identity-summary");
const signInButton = document.querySelector("#sign-in-button");
const signOutButton = document.querySelector("#sign-out-button");
const workspaceGrid = document.querySelector("#workspace-grid");
const historySection = document.querySelector("#history-section");
const refreshButton = document.querySelector("#refresh-button");
const statusFilter = document.querySelector("#filter-status");
const severityFilter = document.querySelector("#filter-severity");
const searchFilter = document.querySelector("#filter-search");
const createdFromFilter = document.querySelector("#filter-created-from");
const createdToFilter = document.querySelector("#filter-created-to");
const exportButton = document.querySelector("#export-button");
const paginationControls = document.querySelector("#pagination-controls");
const paginationSummary = document.querySelector("#pagination-summary");
const paginationPage = document.querySelector("#pagination-page");
const previousPageButton = document.querySelector("#previous-page");
const nextPageButton = document.querySelector("#next-page");

let currentUser = null;
let csrfToken = "";
let authMode = "entra";
let authError = "";
let currentPage = 1;
let totalPages = 0;
let incidentLoadId = 0;
let searchTimer;
let submittingAnalysis = false;
let updatingReview = false;
const INCIDENT_PAGE_SIZE = 10;
const EXPORT_PAGE_SIZE = 100;
const EXPORT_FIELDS = [
  "request_id",
  "description",
  "summary",
  "category",
  "severity",
  "status",
  "created_by_name",
  "reviewer",
  "review_notes",
  "created_at",
  "updated_at",
  "resolved_at",
];

function setFeedback(element, message, isError = false) {
  element.textContent = message;
  element.classList.toggle("error", isError);
  element.hidden = false;
}

function clearFeedback(element) {
  element.textContent = "";
  element.classList.remove("error");
  element.hidden = true;
}

function setButtonBusy(button, busy, busyText) {
  const label = button.querySelector(".button-label");
  if (!label) {
    button.disabled = busy;
    return;
  }
  if (busy) {
    button.dataset.idleLabel = label.textContent;
    label.textContent = busyText;
  } else if (button.dataset.idleLabel) {
    label.textContent = button.dataset.idleLabel;
    delete button.dataset.idleLabel;
  }
  button.disabled = busy;
}

function hasRole(...roles) {
  return Boolean(currentUser && roles.some((role) => currentUser.roles.includes(role)));
}

function updateAuthenticationUI() {
  const localMode = authMode === "local";
  const canView = hasRole("Admin", "Analyst", "Reviewer");
  const canAnalyze = hasRole("Admin", "Analyst");
  const canReview = hasRole("Admin", "Reviewer");

  connectionPanel.hidden = canView;
  workspaceGrid.hidden = !canView;
  historySection.hidden = !canView;
  analyzeForm.closest(".analyze-panel").hidden = !canAnalyze;
  identitySummary.hidden = !currentUser;
  identitySummary.textContent = currentUser
    ? `${localMode ? "Local mode" : currentUser.display_name} · ${currentUser.roles.join(", ") || "No role"}`
    : "";
  signInButton.hidden = Boolean(currentUser) || localMode;
  signOutButton.hidden = !currentUser || localMode;

  if (!currentUser) {
    authMessage.textContent = authError || "Sign in with your organization account to access incident tools.";
    roleSummary.textContent = "";
  } else if (!canView) {
    authMessage.textContent = "Your account is signed in but has no incident workspace role.";
    roleSummary.textContent = "Ask your Microsoft Entra administrator to assign Admin, Analyst, or Reviewer.";
  } else {
    connectionPanel.hidden = true;
    roleSummary.textContent = "";
  }
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) {
    element.className = className;
  }
  if (text !== undefined) {
    element.textContent = text;
  }
  return element;
}

function makeBadge(label, className) {
  return makeElement("span", `badge ${className}`, label);
}

function formatDate(value) {
  if (!value) {
    return "Date unavailable";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "Date unavailable";
  }
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(date);
}

function addListSection(parent, title, values) {
  const section = makeElement("section");
  section.append(makeElement("h4", "", title));
  if (!values.length) {
    section.append(makeElement("p", "muted-detail", "None provided."));
  } else {
    const list = makeElement("ul");
    for (const value of values) {
      list.append(makeElement("li", "", value));
    }
    section.append(list);
  }
  parent.append(section);
}

function renderAnalysis(analysis) {
  analysisResult.replaceChildren();

  const topline = makeElement("div", "result-topline");
  topline.append(
    makeElement("span", "section-kicker", "AI assessment"),
    makeBadge(analysis.severity, `severity-${analysis.severity}`),
  );
  analysisResult.append(topline);
  analysisResult.append(makeElement("h3", "", analysis.summary));
  analysisResult.append(
    makeElement("p", "", `Category: ${analysis.category.replaceAll("_", " ")}. Verify all suggestions before taking action.`),
  );

  const lists = makeElement("div", "result-lists");
  addListSection(lists, "Potential causes", analysis.potential_causes);
  addListSection(lists, "Suggested checks", analysis.troubleshooting_steps);
  analysisResult.append(lists);
  appendEvidence(analysisResult, analysis.evidence || []);
  appendKnowledgeSources(analysisResult, analysis.knowledge_sources || []);
  analysisResult.hidden = false;
}

function appendEvidence(parent, evidence) {
  if (!evidence.length) {
    return;
  }

  const section = makeElement("section", "analysis-evidence");
  section.append(makeElement("h4", "", "Local evidence"));
  const list = makeElement("ul");
  for (const item of evidence) {
    const entry = makeElement("li");
    entry.append(
      makeElement("strong", "", item.source_name),
      makeElement("p", "", item.excerpt),
    );
    list.append(entry);
  }
  section.append(list);
  parent.append(section);
}

function appendKnowledgeSources(parent, sources) {
  if (!sources.length) {
    return;
  }
  const section = makeElement("section", "knowledge-sources");
  section.append(makeElement("h4", "", "Sources"));
  const list = makeElement("ul");
  for (const source of sources) {
    const item = makeElement("li");
    const link = makeElement("a", "", source.title);
    link.href = source.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    item.append(link);
    list.append(item);
  }
  section.append(list);
  parent.append(section);
}

function appendReviewHistory(parent, history) {
  if (!history.length) {
    return;
  }
  const section = makeElement("section", "review-history");
  section.append(makeElement("h4", "review-history-heading", `Review history · ${history.length}`));
  for (const entry of history) {
    const row = makeElement("div", "review-entry");
    row.append(
      makeElement("strong", "", entry.status),
      makeElement("span", "", entry.reviewer ? `by ${entry.reviewer}` : "Reviewer not specified"),
      makeElement("time", "", formatDate(entry.changed_at)),
    );
    if (entry.notes) {
      row.append(makeElement("span", "review-entry-notes", entry.notes));
    }
    section.append(row);
  }
  parent.append(section);
}

function createReviewForm(record) {
  const form = makeElement("form", "review-form");

  const statusLabel = makeElement("label", "", "Review status");
  const statusSelect = makeElement("select");
  statusSelect.name = "status";
  for (const status of ["new", "reviewing", "resolved", "closed"]) {
    const option = makeElement("option", "", status[0].toUpperCase() + status.slice(1));
    option.value = status;
    option.selected = status === record.status;
    statusSelect.append(option);
  }
  statusLabel.append(statusSelect);

  const notesLabel = makeElement("label", "", "Notes");
  const notesInput = makeElement("textarea", "review-notes");
  notesInput.name = "notes";
  notesInput.maxLength = 10000;
  notesInput.placeholder = "Add a review note (optional)";
  notesInput.rows = 1;
  notesInput.value = record.review_notes || "";
  notesLabel.append(notesInput);

  const submit = makeElement("button", "button button-quiet review-submit", "Save review");
  submit.type = "submit";
  form.append(statusLabel, notesLabel, submit);
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    saveReview(record, form, submit);
  });
  return form;
}

function renderIncident(record) {
  const card = makeElement("article", "incident-card");
  const main = makeElement("div", "incident-card-main");

  const heading = makeElement("div", "incident-card-heading");
  heading.append(
    makeElement("h3", "incident-title", record.analysis.summary),
    makeBadge(record.analysis.severity, `severity-${record.analysis.severity}`),
  );
  main.append(heading);
  main.append(makeElement("p", "incident-description", record.description));

  const meta = makeElement("div", "incident-meta");
  meta.append(
    makeBadge(record.status, `status-${record.status}`),
    makeElement("span", "category-label", record.analysis.category.replaceAll("_", " ")),
    makeElement("span", "meta-separator"),
    makeElement("time", "", formatDate(record.created_at)),
  );
  if (record.created_by_name) {
    meta.append(makeElement("span", "category-label", `Created by ${record.created_by_name}`));
  }
  main.append(meta);

  const details = makeElement("div", "detail-grid");
  addListSection(details, "Potential causes", record.analysis.potential_causes);
  addListSection(details, "Suggested checks", record.analysis.troubleshooting_steps);
  main.append(details);
  appendKnowledgeSources(main, record.analysis.knowledge_sources || []);
  appendReviewHistory(main, record.review_history || []);

  const review = makeElement("div", "incident-card-review");
  if (record.reviewer) {
    review.append(makeElement("p", "review-attribution", `Last reviewed by ${record.reviewer}`));
  }
  if (hasRole("Admin", "Reviewer")) {
    review.append(createReviewForm(record));
  }
  card.append(main, review);
  return card;
}

function renderEmptyState(message) {
  const empty = makeElement("div", "empty-state");
  empty.append(
    makeElement("span", "empty-icon", "⌁"),
    makeElement("h3", "", "No incidents match these filters"),
    makeElement("p", "", message),
  );
  incidentList.replaceChildren(empty);
}

function updateStats(totalCount = 0, needsReviewCount = 0, highSeverityCount = 0) {
  document.querySelector("#stat-total").textContent = String(totalCount);
  document.querySelector("#stat-open").textContent = String(needsReviewCount);
  document.querySelector("#stat-high").textContent = String(highSeverityCount);
  document.querySelector("#incident-count").textContent = String(totalCount);
}

function updatePagination(recordCount, totalCount) {
  paginationControls.hidden = totalPages <= 1;
  const firstRecord = totalCount === 0 ? 0 : (currentPage - 1) * INCIDENT_PAGE_SIZE + 1;
  const lastRecord = Math.min(currentPage * INCIDENT_PAGE_SIZE, totalCount);
  paginationSummary.textContent =
    `Showing ${firstRecord.toLocaleString()}–${lastRecord.toLocaleString()} of ${totalCount.toLocaleString()}`;
  paginationPage.textContent = `Page ${currentPage} of ${totalPages}`;
  previousPageButton.disabled = currentPage <= 1;
  nextPageButton.disabled = currentPage >= totalPages;
  if (recordCount === 0 && totalCount === 0) {
    paginationSummary.textContent = "No matching incidents";
  }
}

function readNonnegativeIntegerHeader(response, name) {
  const header = response.headers.get(name);
  if (header === null || !/^\d+$/.test(header)) {
    throw new Error(`The API returned invalid ${name} pagination metadata.`);
  }
  const value = Number(header);
  if (!Number.isSafeInteger(value)) {
    throw new Error(`The API returned invalid ${name} pagination metadata.`);
  }
  return value;
}

function incidentQuery(page, pageSize) {
  const params = new URLSearchParams();
  params.set("page", String(page));
  params.set("page_size", String(pageSize));
  if (statusFilter.value) {
    params.set("status", statusFilter.value);
  }
  if (severityFilter.value) {
    params.set("severity", severityFilter.value);
  }
  if (searchFilter.value.trim()) {
    params.set("search", searchFilter.value.trim());
  }
  if (createdFromFilter.value) {
    params.set("created_from", createdFromFilter.value);
  }
  if (createdToFilter.value) {
    params.set("created_to", createdToFilter.value);
  }
  return params;
}

function csvCell(value) {
  let text = value == null ? "" : String(value);
  if (/^[\u0000-\u0020]*[=+\-@]/.test(text)) {
    text = `'${text}`;
  }
  return `"${text.replaceAll('"', '""')}"`;
}

function incidentsToCsv(records) {
  const rows = [
    EXPORT_FIELDS,
    ...records.map((record) => [
      record.request_id,
      record.description,
      record.analysis.summary,
      record.analysis.category,
      record.analysis.severity,
      record.status,
      record.reviewer,
      record.review_notes,
      record.created_at,
      record.updated_at,
      record.resolved_at,
    ]),
  ];
  return rows.map((row) => row.map(csvCell).join(",")).join("\r\n");
}

async function exportIncidents() {
  if (exportButton.disabled) {
    return;
  }
  exportButton.disabled = true;
  setFeedback(historyFeedback, "Preparing CSV export…");
  try {
    const params = incidentQuery(1, EXPORT_PAGE_SIZE);
    const firstResponse = await requestJson(`/api/incidents?${params.toString()}`);
    const totalCount = readNonnegativeIntegerHeader(firstResponse, "X-Total-Count");
    const totalPages = readNonnegativeIntegerHeader(firstResponse, "X-Total-Pages");
    const records = await firstResponse.json();
    if (!Array.isArray(records)) {
      throw new Error("The API returned an invalid incident list for export.");
    }

    for (let page = 2; page <= totalPages; page += 1) {
      params.set("page", String(page));
      const response = await requestJson(`/api/incidents?${params.toString()}`);
      if (
        readNonnegativeIntegerHeader(response, "X-Total-Count") !== totalCount ||
        readNonnegativeIntegerHeader(response, "X-Total-Pages") !== totalPages
      ) {
        throw new Error("The incident queue changed during export. Please try again.");
      }
      const pageRecords = await response.json();
      if (!Array.isArray(pageRecords)) {
        throw new Error("The API returned an invalid incident list for export.");
      }
      records.push(...pageRecords);
    }

    if (records.length !== totalCount) {
      throw new Error("The incident queue changed during export. Please try again.");
    }

    const blob = new Blob(["\uFEFF", incidentsToCsv(records)], {
      type: "text/csv;charset=utf-8",
    });
    const downloadUrl = URL.createObjectURL(blob);
    const link = makeElement("a");
    link.href = downloadUrl;
    link.download = `incidents-${new Date().toISOString().replaceAll(":", "-")}.csv`;
    document.body.append(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(downloadUrl), 0);
    setFeedback(
      historyFeedback,
      `Exported ${totalCount.toLocaleString()} matching incident${totalCount === 1 ? "" : "s"} as CSV. Store the file securely.`,
    );
  } catch (error) {
    setFeedback(historyFeedback, error.message, true);
  } finally {
    exportButton.disabled = false;
  }
}

async function requestJson(path, options = {}) {
  if (!currentUser) {
    throw new Error("Sign in with your organization account to continue.");
  }

  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: {
        Accept: "application/json",
        ...(options.body ? { "Content-Type": "application/json" } : {}),
        ...(options.method === "POST" || options.method === "PATCH"
          ? { "X-CSRF-Token": csrfToken }
          : {}),
        ...options.headers,
      },
    });
  } catch {
    throw new Error("Could not reach the API. Check that the service is running and try again.");
  }

  if (!response.ok) {
    let detail = `Request failed (${response.status}).`;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : detail;
    } catch {
      // Keep the HTTP status message when the server does not return JSON.
    }
    if (response.status === 401) {
      currentUser = null;
      csrfToken = "";
      updateAuthenticationUI();
      detail = "Your sign-in session expired. Sign in again to continue.";
    } else if (response.status === 403) {
      detail = "Your account is not authorized to perform this action.";
    } else if (response.status === 503) {
      detail = "Microsoft Entra sign-in is not configured on the server.";
    } else if (response.status === 429) {
      const retryAfter = response.headers.get("Retry-After");
      detail = `Rate limit reached.${retryAfter ? ` Try again in ${retryAfter} seconds.` : ""}`;
    }
    throw new Error(detail);
  }
  return response;
}

async function loadIncidents() {
  if (!currentUser || !hasRole("Admin", "Analyst", "Reviewer")) {
    return;
  }
  const loadId = ++incidentLoadId;
  refreshButton.disabled = true;
  clearFeedback(historyFeedback);

  const query = `?${incidentQuery(currentPage, INCIDENT_PAGE_SIZE).toString()}`;

  try {
    const response = await requestJson(`/api/incidents${query}`);
    if (loadId !== incidentLoadId) {
      return;
    }
    const records = await response.json();
    const totalCount = readNonnegativeIntegerHeader(response, "X-Total-Count");
    totalPages = readNonnegativeIntegerHeader(response, "X-Total-Pages");
    const needsReviewCount = readNonnegativeIntegerHeader(response, "X-Needs-Review-Count");
    const highSeverityCount = readNonnegativeIntegerHeader(response, "X-High-Severity-Count");
    if (totalPages > 0 && currentPage > totalPages) {
      currentPage = totalPages;
      await loadIncidents();
      return;
    }
    if (loadId !== incidentLoadId) {
      return;
    }
    updateStats(totalCount, needsReviewCount, highSeverityCount);
    updatePagination(records.length, totalCount);
    if (!records.length) {
      renderEmptyState("Try changing your search or filters, or analyze an incident.");
    } else {
      incidentList.replaceChildren(...records.map(renderIncident));
    }
  } catch (error) {
    if (loadId !== incidentLoadId) {
      return;
    }
    setFeedback(historyFeedback, error.message, true);
    if (!currentUser) {
      incidentLoadId += 1;
      currentPage = 1;
      totalPages = 0;
      refreshButton.disabled = false;
      paginationControls.hidden = true;
      updateStats();
      renderEmptyState("Sign in with your organization account to load the incident queue.");
    }
  } finally {
    if (loadId === incidentLoadId) {
      refreshButton.disabled = false;
    }
  }
}

async function saveReview(record, form, submit) {
  if (updatingReview) {
    return;
  }
  const formData = new FormData(form);
  const payload = {
    status: formData.get("status"),
    notes: String(formData.get("notes") || "").trim() || null,
  };

  updatingReview = true;
  submit.disabled = true;
  try {
    await requestJson(`/api/incidents/${encodeURIComponent(record.request_id)}/review`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    });
    await loadIncidents();
    setFeedback(historyFeedback, "Review saved.");
  } catch (error) {
    setFeedback(historyFeedback, error.message, true);
  } finally {
    updatingReview = false;
    submit.disabled = false;
  }
}

analyzeForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submittingAnalysis) {
    return;
  }
  const description = descriptionInput.value.trim();
  const logFilename = logFilenameInput ? logFilenameInput.value.trim() : "";
  if (!description) {
    descriptionInput.focus();
    return;
  }

  submittingAnalysis = true;
  clearFeedback(analyzeFeedback);
  analysisResult.hidden = true;
  setButtonBusy(analyzeButton, true, "Analyzing…");
  try {
    const response = await requestJson("/api/incidents/analyze", {
      method: "POST",
      body: JSON.stringify({
        description,
        ...(logFilename ? { log_filename: logFilename } : {}),
      }),
    });
    renderAnalysis(await response.json());
    setFeedback(analyzeFeedback, "Analysis complete. Review the suggestions before taking action.");
    descriptionInput.value = "";
    if (logFilenameInput) {
      logFilenameInput.value = "";
    }
    updateCharacterCount();
    await loadIncidents();
  } catch (error) {
    setFeedback(analyzeFeedback, error.message, true);
  } finally {
    submittingAnalysis = false;
    setButtonBusy(analyzeButton, false);
  }
});

function updateCharacterCount() {
  document.querySelector("#character-count").textContent =
    `${descriptionInput.value.length.toLocaleString()} / 10,000`;
}

signInButton.addEventListener("click", () => {
  window.location.assign("/auth/login");
});

signOutButton.addEventListener("click", async () => {
  signOutButton.disabled = true;
  try {
    const response = await fetch("/auth/logout", {
      method: "POST",
      headers: { "X-CSRF-Token": csrfToken },
    });
    if (!response.ok) {
      throw new Error("Could not sign out. Refresh the page and try again.");
    }
    currentUser = null;
    csrfToken = "";
    updateAuthenticationUI();
    incidentLoadId += 1;
    currentPage = 1;
    totalPages = 0;
    updateStats();
    renderEmptyState("Sign in with your organization account to load incidents.");
    authMessage.textContent = "You have signed out.";
  } catch (error) {
    setFeedback(historyFeedback, error.message, true);
  } finally {
    signOutButton.disabled = false;
  }
});

refreshButton.addEventListener("click", loadIncidents);
exportButton.addEventListener("click", exportIncidents);
statusFilter.addEventListener("change", () => {
  currentPage = 1;
  loadIncidents();
});
severityFilter.addEventListener("change", () => {
  currentPage = 1;
  loadIncidents();
});
createdFromFilter.addEventListener("change", () => {
  currentPage = 1;
  loadIncidents();
});
createdToFilter.addEventListener("change", () => {
  currentPage = 1;
  loadIncidents();
});
searchFilter.addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => {
    currentPage = 1;
    loadIncidents();
  }, 300);
});
previousPageButton.addEventListener("click", () => {
  if (currentPage > 1) {
    currentPage -= 1;
    loadIncidents();
  }
});
nextPageButton.addEventListener("click", () => {
  if (currentPage < totalPages) {
    currentPage += 1;
    loadIncidents();
  }
});
descriptionInput.addEventListener("input", updateCharacterCount);

async function initializeAuthentication() {
  try {
    const response = await fetch("/auth/me", { headers: { Accept: "application/json" } });
    if (response.ok) {
      const session = await response.json();
      currentUser = session;
      csrfToken = session.csrf_token;
      authMode = session.auth_mode || "entra";
    } else if (response.status !== 401) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || `Sign-in service returned HTTP ${response.status}.`);
    }
  } catch (error) {
    authError = error.message || "Could not reach the sign-in service.";
  }
  updateAuthenticationUI();
  if (currentUser && hasRole("Admin", "Analyst", "Reviewer")) {
    await loadIncidents();
  } else {
    renderEmptyState("Sign in with your organization account to load incidents.");
  }
}

updateCharacterCount();
void initializeAuthentication();
