import {
  getPresetAnswer,
  isEmptyAnswer,
  readCardValue,
  renderQuestionCard,
  validateAnswer,
} from "./js/components.js";
import { createState, getVisibleCards, saveAnswer, skipAnswer } from "./js/state.js";
import { renderOutcome, renderProfilePreview } from "./js/results.js";

const elements = {
  cardRoot: document.querySelector("#card-root"),
  progressLabel: document.querySelector("#progress-label"),
  progressFill: document.querySelector("#progress-fill"),
  requiredLabel: document.querySelector("#required-label"),
  backButton: document.querySelector("#back-button"),
  skipButton: document.querySelector("#skip-button"),
  nextButton: document.querySelector("#next-button"),
  resetButton: document.querySelector("#reset-button"),
  profilePreview: document.querySelector("#profile-preview"),
  resultPanel: document.querySelector("#result-panel"),
  resultRoot: document.querySelector("#result-root"),
};

let state;

init();

async function init() {
  try {
    const response = await fetch("/api/onboarding-spec");
    if (!response.ok) throw new Error("Nie udało się pobrać konfiguracji onboardingu.");

    const spec = await response.json();
    state = createState(spec);
    bindEvents();
    render();
  } catch (error) {
    elements.cardRoot.innerHTML = `
      <div class="error-box">
        <strong>Nie można uruchomić onboardingu.</strong>
        <p>${error.message}</p>
      </div>
    `;
  }
}

function bindEvents() {
  elements.backButton.addEventListener("click", goBack);
  elements.skipButton.addEventListener("click", skipCurrentCard);
  elements.nextButton.addEventListener("click", goNext);
  elements.resetButton.addEventListener("click", resetFlow);
  elements.cardRoot.addEventListener("change", handleCardChange);
  elements.cardRoot.addEventListener("input", handleCardInput);
  elements.cardRoot.addEventListener("click", handleCardClick);
}

function render() {
  const cards = getVisibleCards(state);
  const card = cards[state.currentIndex];
  const value = state.answers[card.id];

  elements.cardRoot.innerHTML = renderQuestionCard(card, value, state.errors[card.id]);
  renderProgress(cards, card);
  renderNavigation(cards, card);
  renderSideColumn();
}

function renderProgress(cards, card) {
  const current = state.currentIndex + 1;
  const total = Math.max(cards.length, 1);
  const progress = Math.round((current / total) * 100);

  elements.progressLabel.textContent = `Pytanie ${current} z ${total}`;
  elements.requiredLabel.textContent = card.required ? "Wymagane" : "Opcjonalne";
  elements.requiredLabel.className = card.required ? "" : "optional";
  elements.progressFill.style.width = `${progress}%`;
}

function renderNavigation(cards, card) {
  elements.backButton.disabled = state.currentIndex === 0;
  elements.skipButton.classList.toggle("hidden", Boolean(card.required));
  elements.nextButton.textContent = state.currentIndex === cards.length - 1 ? "Zobacz wynik" : "Dalej";
}

function renderSideColumn() {
  elements.profilePreview.innerHTML = renderProfilePreview(state);

  if (state.completed) {
    elements.resultRoot.innerHTML = renderOutcome(state);
    elements.resultPanel.classList.remove("hidden");
  } else {
    elements.resultPanel.classList.add("hidden");
  }
}

function handleCardClick(event) {
  const presetButton = event.target.closest("[data-preset-index]");
  if (!presetButton) return;

  const card = getCurrentCard();
  const presetAnswer = getPresetAnswer(card, Number(presetButton.dataset.presetIndex));
  if (!presetAnswer) return;

  state.completed = false;
  saveAnswer(state, card, presetAnswer);
  render();
}

function handleCardChange(event) {
  const card = getCurrentCard();

  if (card.type === "multi_select" && card.max_selected) {
    const value = readCardValue(card, elements.cardRoot);
    if (value.length > card.max_selected) {
      event.target.checked = false;
      state.errors[card.id] = `Możesz wybrać maksymalnie ${card.max_selected} odpowiedzi.`;
      render();
      return;
    }
  }

  const shouldRerenderLocation = event.target.name === `${card.id}-mode`;
  commitCurrentAnswer({ rerender: card.type !== "location_select" || shouldRerenderLocation });
}

function handleCardInput(event) {
  if (event.target.matches("[data-range-min], [data-range-max]")) {
    const labelInput = elements.cardRoot.querySelector("[data-range-label]");
    if (labelInput) labelInput.value = "";
  }

  commitCurrentAnswer({ rerender: false });
}

function goBack() {
  if (state.currentIndex === 0) return;
  state.currentIndex -= 1;
  state.completed = false;
  render();
}

function skipCurrentCard() {
  const card = getCurrentCard();
  if (card.required) return;

  skipAnswer(state, card);
  moveForwardOrComplete();
}

function goNext() {
  const card = getCurrentCard();
  const value = readCardValue(card, elements.cardRoot);
  const validation = validateAnswer(card, value);

  if (!validation.valid) {
    state.errors[card.id] = validation.message;
    render();
    return;
  }

  if (!isEmptyAnswer(card, value)) {
    saveAnswer(state, card, value);
  } else {
    skipAnswer(state, card);
  }

  moveForwardOrComplete();
}

function moveForwardOrComplete() {
  const cards = getVisibleCards(state);

  if (state.currentIndex >= cards.length - 1) {
    state.completed = true;
  } else {
    state.currentIndex += 1;
    state.completed = false;
  }

  render();
}

function resetFlow() {
  state = createState(state.spec);
  render();
}

function commitCurrentAnswer({ rerender }) {
  const card = getCurrentCard();
  const value = readCardValue(card, elements.cardRoot);

  if (isEmptyAnswer(card, value)) {
    skipAnswer(state, card);
  } else {
    state.completed = false;
    saveAnswer(state, card, value);
  }

  if (rerender) {
    render();
  } else {
    renderSideColumn();
  }
}

function getCurrentCard() {
  return getVisibleCards(state)[state.currentIndex];
}
