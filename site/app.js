const app = document.querySelector("#app");

const state = {
  dataset: null,
  selectedYears: new Set(),
  selectedCount: 10,
  quiz: null,
};

const labels = ["ア", "イ", "ウ", "エ"];

function shuffle(items) {
  const copy = [...items];
  for (let index = copy.length - 1; index > 0; index -= 1) {
    const swapIndex = Math.floor(Math.random() * (index + 1));
    [copy[index], copy[swapIndex]] = [copy[swapIndex], copy[index]];
  }
  return copy;
}

function dataUrl(path) {
  return new URL(path, document.baseURI).toString();
}

async function loadDataset() {
  const response = await fetch(dataUrl("./data/questions.json"));
  if (!response.ok) {
    throw new Error("問題データの読み込みに失敗しました。");
  }
  return response.json();
}

function render() {
  if (!state.dataset) {
    return;
  }
  if (!state.quiz) {
    renderSetup();
    return;
  }
  if (state.quiz.currentIndex >= state.quiz.questions.length) {
    renderResult();
    return;
  }
  renderQuiz();
}

function renderSetup() {
  const template = document.querySelector("#setup-template");
  app.replaceChildren(template.content.cloneNode(true));

  const yearList = app.querySelector("[data-year-list]");
  const countList = app.querySelector("[data-count-list]");
  const summary = app.querySelector("[data-selection-summary]");
  const startButton = app.querySelector("[data-start-button]");

  state.dataset.exams.forEach((exam) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "choice-card";
    button.dataset.yearId = exam.id;
    if (state.selectedYears.has(exam.id)) {
      button.classList.add("is-selected");
    }
    button.innerHTML = `
      <span class="choice-title">${exam.label}</span>
      <span class="choice-subtitle">${exam.questionCount}問</span>
    `;
    button.addEventListener("click", () => {
      if (state.selectedYears.has(exam.id)) {
        state.selectedYears.delete(exam.id);
      } else {
        state.selectedYears.add(exam.id);
      }
      renderSetup();
    });
    yearList.append(button);
  });

  [10, 20, 30].forEach((count) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "count-card";
    if (state.selectedCount === count) {
      button.classList.add("is-selected");
    }
    button.textContent = `${count}問`;
    button.addEventListener("click", () => {
      state.selectedCount = count;
      renderSetup();
    });
    countList.append(button);
  });

  const selectedYears = [...state.selectedYears];
  summary.textContent =
    selectedYears.length === 0
      ? "少なくとも 1 年度を選択してください。"
      : `${selectedYears.length} 年度から ${state.selectedCount} 問をランダム出題します。`;

  startButton.disabled = selectedYears.length === 0;
  startButton.addEventListener("click", startQuiz);
}

function startQuiz() {
  const selectedYearIds = [...state.selectedYears];
  const pool = state.dataset.questions.filter((question) =>
    selectedYearIds.includes(question.year)
  );
  const quizQuestions = shuffle(pool).slice(0, state.selectedCount);

  state.quiz = {
    questions: quizQuestions,
    answers: [],
    currentIndex: 0,
  };

  render();
}

function renderQuiz() {
  const template = document.querySelector("#quiz-template");
  app.replaceChildren(template.content.cloneNode(true));

  const quiz = state.quiz;
  const question = quiz.questions[quiz.currentIndex];
  const answer = quiz.answers[quiz.currentIndex];

  app.querySelector("[data-progress-label]").textContent = `${quiz.currentIndex + 1} / ${quiz.questions.length}`;
  app.querySelector("[data-progress-bar]").style.width = `${
    ((quiz.currentIndex + (answer ? 1 : 0)) / quiz.questions.length) * 100
  }%`;
  app.querySelector("[data-year-pill]").textContent = `${question.year}年度`;
  app.querySelector("[data-number-pill]").textContent = `問 ${question.questionNumber}`;
  app.querySelector("[data-summary-text]").textContent = question.summary || "問題画像を見て解答してください。";

  const image = app.querySelector("[data-question-image]");
  image.src = dataUrl(question.image);
  image.alt = `${question.year}年度 問${question.questionNumber} の問題画像`;

  const answerGrid = app.querySelector("[data-answer-grid]");
  labels.forEach((label) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "answer-button";
    button.textContent = label;
    button.disabled = Boolean(answer);

    if (answer) {
      if (label === question.correctAnswer) {
        button.classList.add("is-correct");
      } else if (label === answer.selected) {
        button.classList.add("is-wrong");
      }
    } else {
      button.addEventListener("click", () => answerQuestion(label));
    }

    answerGrid.append(button);
  });

  const resetButton = app.querySelector("[data-reset-button]");
  resetButton.addEventListener("click", resetQuiz);

  if (answer) {
    showFeedback(question, answer);
  }
}

function answerQuestion(selected) {
  const quiz = state.quiz;
  const question = quiz.questions[quiz.currentIndex];
  quiz.answers[quiz.currentIndex] = {
    selected,
    correct: selected === question.correctAnswer,
  };
  renderQuiz();
}

function showFeedback(question, answer) {
  const feedbackCard = app.querySelector("[data-feedback-card]");
  const status = app.querySelector("[data-feedback-status]");
  const correctOptionText = question.correctOptionText
    ? `（${question.correctOptionText}）`
    : "";

  feedbackCard.classList.remove("hidden");
  status.textContent = answer.correct ? "正解です" : "不正解です";
  status.className = `feedback-status ${answer.correct ? "is-correct" : "is-wrong"}`;
  app.querySelector(
    "[data-feedback-answer]"
  ).textContent = `あなたの解答: ${answer.selected} / 正解: ${question.correctAnswer}${correctOptionText}`;
  app.querySelector("[data-feedback-text]").textContent = question.explanation;

  const nextButton = app.querySelector("[data-next-button]");
  const isLast = state.quiz.currentIndex === state.quiz.questions.length - 1;
  nextButton.textContent = isLast ? "結果を見る" : "次の問題へ";
  nextButton.addEventListener("click", () => {
    state.quiz.currentIndex += 1;
    render();
  });
}

function renderResult() {
  const template = document.querySelector("#result-template");
  app.replaceChildren(template.content.cloneNode(true));

  const correctCount = state.quiz.answers.filter((answer) => answer.correct).length;
  const total = state.quiz.questions.length;
  const scoreRate = Math.round((correctCount / total) * 100);

  app.querySelector("[data-score-count]").textContent = String(correctCount);
  app.querySelector("[data-score-total]").textContent = ` / ${total}`;
  app.querySelector("[data-score-rate]").textContent = `正答率 ${scoreRate}%`;
  app.querySelector("[data-reset-button]").addEventListener("click", resetQuiz);

  const reviewList = app.querySelector("[data-review-list]");
  state.quiz.questions.forEach((question, index) => {
    const answer = state.quiz.answers[index];
    const card = document.createElement("article");
    card.className = `review-card ${answer.correct ? "is-correct" : "is-wrong"}`;
    card.innerHTML = `
      <p class="review-title">${question.year}年度 問${question.questionNumber}</p>
      <p class="review-meta">あなたの解答: ${answer.selected} / 正解: ${question.correctAnswer}</p>
      <p class="review-explanation">${question.explanation}</p>
    `;
    reviewList.append(card);
  });
}

function resetQuiz() {
  state.quiz = null;
  render();
}

async function bootstrap() {
  try {
    state.dataset = await loadDataset();
    state.dataset.exams.forEach((exam) => state.selectedYears.add(exam.id));
    render();
  } catch (error) {
    app.innerHTML = `<section class="panel panel-loading"><p>${
      error instanceof Error ? error.message : "読み込みに失敗しました。"
    }</p></section>`;
  }
}

bootstrap();
