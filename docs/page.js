const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

const hero = document.querySelector(".hero-media");
const heroPlay = hero.querySelector(".hero-play");

function setHeroMotion(mode) {
  if (mode) hero.dataset.motion = mode;
  else delete hero.dataset.motion;
  const action = mode ? "Stop" : "Play";
  heroPlay.textContent = action;
  heroPlay.setAttribute("aria-label", action + " kernel animation");
}

function applyMotionPreference() {
  setHeroMotion(reducedMotion.matches ? "" : "loop");
}

heroPlay.addEventListener("click", () => {
  setHeroMotion(hero.dataset.motion ? "" : reducedMotion.matches ? "once" : "loop");
});
hero.querySelector(".hero-pop").addEventListener("animationend", () => {
  if (hero.dataset.motion === "once") setHeroMotion("");
});
reducedMotion.addEventListener("change", applyMotionPreference);
applyMotionPreference();
heroPlay.hidden = false;

const gate = document.querySelector(".gate-demo");
const attempts = [...gate.querySelectorAll("[data-try]")];
const result = gate.querySelector(".gate-result");
const verdict = gate.querySelector(".verdict-word");
const reason = gate.querySelector(".verdict-reason");
const reset = gate.querySelector(".reset");
const refusalReasons = {
  "test-file": "The test file is outside this part’s list of files.",
  "other-file": "That file is outside this part’s list of files.",
  check: "The check for this part failed."
};
let lastRefusal;

function showVerdict(state, word, message) {
  result.dataset.state = state;
  verdict.textContent = word;
  reason.textContent = message;
}

for (const button of attempts) {
  button.addEventListener("click", () => {
    for (const option of attempts) {
      option.setAttribute("aria-pressed", String(option === button));
    }
    const attempt = button.dataset.try;
    if (attempt === "pass") {
      showVerdict("passed", "PASSED", "This part met every rule. The gate keeps it.");
    } else if (lastRefusal && attempt !== lastRefusal) {
      showVerdict("parked", "PARKED", refusalReasons[attempt] + " Two tries failed. A person takes a look.");
    } else {
      lastRefusal = attempt;
      showVerdict("refused", "REFUSED", refusalReasons[attempt] + " The helper can fix it and try again.");
      return;
    }
    lastRefusal = undefined;
  });
}

reset.addEventListener("click", () => {
  lastRefusal = undefined;
  for (const option of attempts) {
    option.setAttribute("aria-pressed", "false");
  }
  showVerdict("waiting", "Waiting", "Choose a hand-in to check.");
  attempts[0].focus();
});

gate.hidden = false;
document.querySelector(".gate-fallback").hidden = true;

for (const button of document.querySelectorAll(".diagram-control")) {
  const section = button.closest("section");
  const image = document.getElementById(button.getAttribute("aria-controls")).querySelector("img");
  const original = image.getAttribute("src");
  const moving = original.replace("pictures/", "pictures/moving/");
  const title = section.querySelector("h2").textContent.toLowerCase();
  const stages = [...section.querySelectorAll("[data-start]")];
  let playing = !reducedMotion.matches;
  let timer;
  let playCount = 0;

  function setButton() {
    const action = playing ? (reducedMotion.matches ? "Stop" : "Hide") : "Play";
    button.textContent = action;
    button.setAttribute("aria-label", action + " " + title + " picture");
  }

  function showStage(seconds) {
    const current = stages.findLastIndex(stage => Number(stage.dataset.start) <= seconds);
    stages.forEach((stage, index) => {
      if (index === current) stage.setAttribute("aria-current", "step");
      else stage.removeAttribute("aria-current");
    });
  }

  function play() {
    playing = true;
    image.hidden = false;
    image.loading = "eager";
    // A fresh URL starts the SVG and its stage captions from the same point.
    image.src = moving + "?play=" + ++playCount;
    setButton();
  }

  function stop() {
    playing = false;
    clearInterval(timer);
    showStage(-1);
    image.hidden = !reducedMotion.matches;
    image.src = original;
    setButton();
  }

  image.addEventListener("load", () => {
    clearInterval(timer);
    if (!playing || !stages.length) return;
    const start = performance.now();
    showStage(0);
    timer = setInterval(() => showStage(((performance.now() - start) / 1000) % 18), 80);
  });
  image.addEventListener("error", () => {
    if (image.getAttribute("src") !== original) stop();
    else {
      clearInterval(timer);
      showStage(-1);
      button.hidden = true;
    }
  });

  button.addEventListener("click", () => {
    if (playing) stop();
    else play();
  });
  reducedMotion.addEventListener("change", () => {
    if (reducedMotion.matches) stop();
    else play();
  });

  if (playing && image.complete && image.naturalWidth) play();
  setButton();
  button.hidden = false;
}

if ("IntersectionObserver" in window) {
  const entrances = new IntersectionObserver((entries, observer) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      entry.target.classList.add("has-entered");
      observer.unobserve(entry.target);
    }
  });

  for (const section of document.querySelectorAll("main .section")) {
    const parts = [...section.querySelectorAll("[data-rise]")];
    parts.forEach((part, index) => {
      part.style.setProperty("--rise-delay", Math.min(index, 2) * 75 + "ms");
      entrances.observe(part);
    });
  }
}
