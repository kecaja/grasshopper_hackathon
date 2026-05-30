const elements = {
  chatLog: document.querySelector("#chat-log"),
  chatForm: document.querySelector("#chat-form"),
  chatInput: document.querySelector("#chat-input"),
  sendButton: document.querySelector("#send-button"),
  stepPill: document.querySelector("#step-pill"),
  fileQuestion: document.querySelector("#file-question"),
  floorPlanInput: document.querySelector("#floor-plan-input"),
  skipFileButton: document.querySelector("#skip-file-button"),
  inputSummary: document.querySelector("#input-summary"),
  analyzeButton: document.querySelector("#analyze-button"),
  resetButton: document.querySelector("#reset-button"),
  statusText: document.querySelector("#status-text"),
  reportPanel: document.querySelector("#report-panel"),
  reportRoot: document.querySelector("#report-root"),
};

const initialState = () => ({
  step: "listing_url",
  messages: [],
  inputs: {
    url: "",
    notes: "",
    floorPlan: null,
    floorPlanSkipped: false,
  },
  analyzing: false,
  ready: false,
  resultsMode: false,
});

let state = initialState();

init();

function init() {
  bindEvents();
  addBotMessage(
    "Cześć! Podeślij link do oferty dewelopera. Możesz od razu dopisać, co jest dla Ciebie ważne, np. cisza, dojazd, balkon albo odsprzedaż.",
  );
  render();
}

function bindEvents() {
  elements.chatForm.addEventListener("submit", handleChatSubmit);
  elements.floorPlanInput.addEventListener("change", handleFileSelected);
  elements.skipFileButton.addEventListener("click", skipFloorPlan);
  elements.analyzeButton.addEventListener("click", analyzeFlat);
  elements.resetButton.addEventListener("click", resetConversation);
}

function handleChatSubmit(event) {
  event.preventDefault();
  const text = elements.chatInput.value.trim();
  if (!text) return;

  addUserMessage(text);
  elements.chatInput.value = "";

  if (state.step === "listing_url") {
    handleListingAnswer(text);
  } else if (state.step === "floor_plan") {
    handleFloorPlanTextAnswer(text);
  } else if (state.step === "priorities") {
    handlePrioritiesAnswer(text);
  } else if (state.ready) {
    addBotMessage("Mam już komplet danych. Możesz uruchomić analizę przyciskiem po prawej stronie.");
  }

  render();
}

function handleListingAnswer(text) {
  const url = extractUrl(text);

  if (!url) {
    addBotMessage("Potrzebuję linku zaczynającego się od http:// albo https://. Wklej proszę adres oferty.");
    return;
  }

  state.inputs.url = url;
  const possibleNotes = text.replace(url, "").trim();
  if (possibleNotes.length > 12) {
    appendNotes(possibleNotes);
  }

  state.step = "floor_plan";
  addBotMessage(
    "Super, mam link. Masz rzut mieszkania jako obraz albo PDF? Możesz go dodać tutaj albo kliknąć „Nie mam rzutu”.",
  );
}

function handleFloorPlanTextAnswer(text) {
  if (isSkipIntent(text)) {
    state.inputs.floorPlanSkipped = true;
    finishFloorPlanStep();
    return;
  }

  addBotMessage("Jeśli masz rzut, dodaj plik przyciskiem pod rozmową. Jeśli nie masz, napisz „nie mam” albo kliknij przycisk pomijania.");
}

function handleFileSelected(event) {
  const file = event.target.files?.[0];
  if (!file) return;

  state.inputs.floorPlan = file;
  state.inputs.floorPlanSkipped = false;
  addUserMessage(`Dodałem rzut: ${file.name}`);
  finishFloorPlanStep();
  render();
}

function skipFloorPlan() {
  state.inputs.floorPlan = null;
  state.inputs.floorPlanSkipped = true;
  addUserMessage("Nie mam teraz rzutu mieszkania.");
  finishFloorPlanStep();
  render();
}

function finishFloorPlanStep() {
  if (state.inputs.notes.length >= 20) {
    markReady();
    return;
  }

  state.step = "priorities";
  addBotMessage(
    "Ostatnie pytanie: co mam szczególnie sprawdzić w tej ofercie? Napisz 2-4 priorytety, np. układ, hałas, słońce, dojazd, cena, potencjał odsprzedaży.",
  );
}

function handlePrioritiesAnswer(text) {
  appendNotes(text);
  markReady();
}

function markReady() {
  state.step = "ready";
  state.ready = true;
  addBotMessage("Mam komplet danych do analizy. Sprawdź podsumowanie po prawej i kliknij „Analizuj mieszkanie”.");
}

async function analyzeFlat() {
  if (!state.ready || state.analyzing) return;

  state.analyzing = true;
  state.resultsMode = true;
  elements.reportPanel.classList.remove("hidden");
  elements.reportRoot.innerHTML = `
    <section class="loading-state">
      <span class="badge">Analiza w toku</span>
      <h2>Przygotowuję wizualizację 3D i raport mieszkania.</h2>
      <p>Najpierw identyfikuję rzut w przesłanym pliku, potem generuję wizualizację i analizuję ofertę.</p>
    </section>
  `;
  render();

  const formData = new FormData();
  formData.append("url", state.inputs.url);
  formData.append("notes", state.inputs.notes || "Brak dodatkowych priorytetów.");
  if (state.inputs.floorPlan) {
    formData.append("floor_plan", state.inputs.floorPlan);
  }

  try {
    const response = await fetch("/api/analyze", {
      method: "POST",
      body: formData,
    });
    const payload = await response.json();

    if (!response.ok) {
      throw new Error(payload.detail || "Nie udało się wykonać analizy.");
    }

    addBotMessage("Analiza gotowa. Raport pojawił się po prawej stronie.");
    renderReport(payload.report, payload.visualization);
    elements.reportPanel.classList.remove("hidden");
  } catch (error) {
    addBotMessage(`Nie udało się wykonać analizy: ${error.message}`);
    elements.reportPanel.classList.remove("hidden");
    elements.reportRoot.innerHTML = `<div class="error-box">${escapeHtml(error.message)}</div>`;
  } finally {
    state.analyzing = false;
    render();
  }
}

function resetConversation() {
  state = initialState();
  elements.floorPlanInput.value = "";
  elements.reportPanel.classList.add("hidden");
  elements.reportRoot.innerHTML = "";
  addBotMessage(
    "Zaczynamy od nowa. Podeślij link do oferty dewelopera. Możesz od razu dopisać najważniejsze priorytety.",
  );
  render();
}

function render() {
  renderMode();
  renderMessages();
  renderStep();
  renderInputs();
}

function renderMode() {
  document.body.classList.toggle("ready-mode", state.ready);
  document.body.classList.toggle("results-mode", state.resultsMode);
}

function renderMessages() {
  elements.chatLog.innerHTML = state.messages
    .map(
      (message) => `
        <article class="message ${message.role}">
          <span>${message.role === "bot" ? "FlatWise" : "Ty"}</span>
          <p>${escapeHtml(message.text)}</p>
        </article>
      `,
    )
    .join("");
  elements.chatLog.scrollTop = elements.chatLog.scrollHeight;
}

function renderStep() {
  const labels = {
    listing_url: "Pytanie 1/3",
    floor_plan: state.inputs.notes.length >= 20 ? "Pytanie 2/2" : "Pytanie 2/3",
    priorities: "Pytanie 3/3",
    ready: "Gotowe",
  };

  elements.stepPill.textContent = state.analyzing ? "Analiza" : labels[state.step] || "Start";
  elements.fileQuestion.classList.toggle("hidden", state.step !== "floor_plan");
  elements.chatInput.disabled = state.analyzing;
  elements.sendButton.disabled = state.analyzing;
  elements.analyzeButton.disabled = !state.ready || state.analyzing;
  elements.analyzeButton.textContent = state.analyzing ? "Analizuję..." : "Analizuj mieszkanie";

  if (state.step === "floor_plan") {
    elements.chatInput.placeholder = "Napisz „nie mam”, jeśli chcesz pominąć rzut...";
  } else if (state.step === "priorities") {
    elements.chatInput.placeholder = "Np. cisza, dobry układ, odsprzedaż, dojazd...";
  } else {
    elements.chatInput.placeholder = "Napisz odpowiedź...";
  }
}

function renderInputs() {
  const rows = [
    ["Link do oferty", state.inputs.url || "Jeszcze nie podano"],
    ["Rzut mieszkania", formatFloorPlan()],
    ["Priorytety do analizy", state.inputs.notes || "Jeszcze nie podano"],
  ];

  elements.inputSummary.innerHTML = rows
    .map(
      ([label, value]) => `
        <div>
          <dt>${escapeHtml(label)}</dt>
          <dd>${escapeHtml(value)}</dd>
        </div>
      `,
    )
    .join("");

  if (state.analyzing) {
    elements.statusText.textContent = "Pobieram ofertę i przygotowuję raport. To może potrwać kilkanaście sekund.";
  } else if (state.ready) {
    elements.statusText.textContent = "Dane są gotowe. Możesz uruchomić analizę.";
  } else {
    elements.statusText.textContent = "Odpowiedz na pytania w czacie, żeby uruchomić analizę.";
  }
}

function renderReport(report, visualization = {}) {
  elements.reportRoot.innerHTML = `
    ${renderVisualization(visualization)}

    <section class="verdict">
      <span class="badge">${escapeHtml(report.verdict || "Wymaga sprawdzenia")}</span>
      <strong>${escapeHtml(report.one_sentence || "Brak krótkiego podsumowania.")}</strong>
      <p>Pewność: ${escapeHtml(String(report.confidence ?? "?"))}%</p>
    </section>

    <section class="report-grid">
      ${renderAnalysisCard("Układ", report.layout_analysis)}
      ${renderAnalysisCard("Lokalizacja", report.location_analysis)}
      ${renderAnalysisCard("Finanse i odsprzedaż", report.financial_resale_view)}
    </section>

    ${renderListSection("Fakty z oferty", report.facts_found)}
    ${renderListSection("Ryzyka i deal-breakery", report.deal_breakers)}
    ${renderListSection("Pytania do dewelopera", report.questions_for_developer)}
    ${renderListSection("Następne kroki due diligence", report.due_diligence_next_steps)}
    ${renderListSection("Co zmieniłoby rekomendację", report.what_would_change_my_mind)}
    ${renderListSection("Notatki o źródłach", report.source_notes)}
    ${report.raw_response ? `<pre>${escapeHtml(report.raw_response)}</pre>` : ""}
  `;
}

function renderVisualization(visualization = {}) {
  if (visualization.status === "ready" && visualization.image_data_url) {
    return `
      <section class="visualization-section">
        <div>
          <p class="eyebrow">Wizualizacja 3D</p>
          <h2>Rzut mieszkania przetworzony przez Nano Banana</h2>
        </div>
        <img src="${escapeAttribute(visualization.image_data_url)}" alt="Wizualizacja 3D rzutu mieszkania wygenerowana przez Nano Banana" />
        ${visualization.text ? `<p>${escapeHtml(visualization.text)}</p>` : ""}
      </section>
    `;
  }

  if (visualization.source_image_data_url) {
    return `
      <section class="visualization-section muted-visualization">
        <div>
          <p class="eyebrow">Wizualizacja 3D</p>
          <h2>Nie udało się wygenerować wizualizacji Nano Banana</h2>
        </div>
        <img src="${escapeAttribute(visualization.source_image_data_url)}" alt="Grafika rzutu mieszkania wyodrębniona z przesłanego pliku" />
        <p>${escapeHtml(visualization.message || "Pokazuję zidentyfikowany rzut źródłowy zamiast wizualizacji 3D.")}</p>
      </section>
    `;
  }

  return `
    <section class="visualization-section muted-visualization">
      <div>
        <p class="eyebrow">Wizualizacja 3D</p>
        <h2>Brak wizualizacji rzutu</h2>
      </div>
      <p>${escapeHtml(visualization.message || "Nie dodano rzutu albo nie udało się zidentyfikować grafiki w PDF.")}</p>
    </section>
  `;
}

function renderAnalysisCard(title, data = {}) {
  return `
    <article class="analysis-card">
      <h3>${escapeHtml(title)} <span>${escapeHtml(String(data.score ?? "?"))}/10</span></h3>
      ${renderMiniList("Plusy", data.positives)}
      ${renderMiniList("Ryzyka", data.risks)}
      ${renderMiniList("Braki danych", data.missing_information)}
    </article>
  `;
}

function renderMiniList(title, items = []) {
  if (!items?.length) return "";
  return `
    <div class="list-section compact">
      <h4>${escapeHtml(title)}</h4>
      <ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
    </div>
  `;
}

function renderListSection(title, items = []) {
  if (!items?.length) return "";
  return `
    <section class="list-section">
      <h3>${escapeHtml(title)}</h3>
      <ul>${items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
    </section>
  `;
}

function addBotMessage(text) {
  state.messages.push({ role: "bot", text });
}

function addUserMessage(text) {
  state.messages.push({ role: "user", text });
}

function appendNotes(text) {
  const cleaned = text.trim();
  if (!cleaned) return;
  state.inputs.notes = state.inputs.notes ? `${state.inputs.notes}\n${cleaned}` : cleaned;
}

function extractUrl(text) {
  const match = text.match(/https?:\/\/[^\s]+/i);
  if (!match) return "";

  try {
    return new URL(match[0]).toString();
  } catch {
    return "";
  }
}

function isSkipIntent(text) {
  return /\b(nie mam|pomiń|pomin|bez rzutu|brak|skip)\b/i.test(text);
}

function formatFloorPlan() {
  if (state.inputs.floorPlan) return state.inputs.floorPlan.name;
  if (state.inputs.floorPlanSkipped) return "Pominięto";
  return "Jeszcze nie podano";
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function escapeAttribute(value) {
  return escapeHtml(value);
}
