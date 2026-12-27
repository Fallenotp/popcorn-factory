const factory = {
  jobs: [
    {
      job: "Temperature converter",
      state: "building",
      quiet_minutes: 2,
      snapshot: "2026-12-26T09:34",
      passed: 2,
      tasks: 3,
      blockers: [
        { cause: "Changed a file outside the part", count: 1, last: "2026-12-26T09:12" },
        { cause: "The part’s test failed", count: 2, last: "2026-12-26T09:24" }
      ],
      parts: [
        { name: "Convert temperatures", state: "PASSED", needs: [], reason: "The conversion test passed." },
        { name: "Read the input", state: "PASSED", needs: ["Convert temperatures"], reason: "The input test passed." },
        { name: "Show the answer", state: "building", needs: ["Read the input"], reason: "The helper is building the display." }
      ]
    },
    {
      job: "Temperature converter",
      state: "PARKED",
      quiet_minutes: 7,
      snapshot: "2026-12-26T09:44",
      passed: 1,
      tasks: 3,
      blockers: [
        { cause: "The part’s test failed", count: 2, last: "2026-12-26T09:37" },
        { cause: "Changed a file outside the part", count: 1, last: "2026-12-26T09:30" }
      ],
      parts: [
        { name: "Convert temperatures", state: "PASSED", needs: [], reason: "The conversion test passed." },
        { name: "Read the input", state: "PARKED", needs: ["Convert temperatures"], reason: "The input test failed on two tries." },
        { name: "Show the answer", state: "waiting", needs: ["Read the input"], reason: "The input part must pass first." }
      ]
    },
    {
      job: "Temperature converter",
      state: "DONE",
      quiet_minutes: 0,
      passed: 3,
      tasks: 3,
      blockers: [],
      parts: [
        { name: "Convert temperatures", state: "PASSED", needs: [], reason: "The conversion test passed." },
        { name: "Read the input", state: "PASSED", needs: ["Convert temperatures"], reason: "The input test passed." },
        { name: "Show the answer", state: "PASSED", needs: ["Read the input"], reason: "The display test passed." }
      ]
    }
  ]
};

const byId = id => document.getElementById(id);
const escape = value => String(value).replace(/[&<>"']/g, character => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
})[character]);

document.querySelectorAll(".commands li").forEach(row => {
  row.insertAdjacentHTML("afterbegin", '<svg viewBox="0 0 120 120" aria-hidden="true"><use href="#raw-kernel"/></svg>');
});

const example = byId("example");
const navigation = [...document.querySelectorAll(".navigation a")];
const views = [...document.querySelectorAll(".view")];
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let kernelTimer;

function stopKernelReplay() {
  if (kernelTimer === undefined) return;
  window.clearTimeout(kernelTimer);
  kernelTimer = undefined;
  byId("now-grid").querySelector(".part-list").classList.remove("replay");
  byId("play-kernels").setAttribute("aria-label", "Play part movement");
}

const partDescriptions = {
  "Convert temperatures": "Convert between Celsius and Fahrenheit.",
  "Read the input": "Read the temperature and its unit.",
  "Show the answer": "Show the converted temperature."
};

function partMark(state) {
  const shape = {
    PASSED: '<g class="raw"><use href="#raw-kernel"/></g><g class="popped"><use href="#popped-kernel"/></g>',
    REFUSED: '<use href="#refused-kernel"/>',
    PARKED: '<use href="#refused-kernel"/>'
  }[state] ?? '<use href="#raw-kernel"/>';
  return `<svg class="kernel-mark" viewBox="0 0 120 120" aria-hidden="true">${shape}</svg>`;
}

function orderedParts(parts) {
  const byName = new Map(parts.map(part => [part.name, part]));
  const visited = new Set();
  const result = [];

  function visit(part) {
    if (!part || visited.has(part)) return;
    visited.add(part);
    part.needs.forEach(name => visit(byName.get(name)));
    result.push(part);
  }

  parts.forEach(visit);
  return result;
}

function partButton(part, index) {
  const name = part.name === "Convert temperatures"
    ? 'Convert<span class="long-name"> temperatures</span>' : escape(part.name);
  return `<li class="part-slot">
    <button type="button" class="part" id="part-${index}" data-state="${escape(part.state)}"
      aria-label="${escape(part.name)}, ${escape(part.state)}" aria-expanded="false" aria-controls="part-detail">
      <span class="kernel-press">${partMark(part.state)}</span>
      <span class="part-name">${name}</span>
      <span class="part-state">${escape(part.state)}</span>
    </button>
  </li>`;
}

function partFacts(part, parts) {
  const gateWord = ["PASSED", "REFUSED", "PARKED"].includes(part.state) ? part.state : "No verdict yet";
  const worker = part.state === "waiting" ? "Waiting for a helper" : "Dot’s helpers";
  const needs = part.needs.map(name => {
    const dependency = parts.find(item => item.name === name);
    return dependency ? `${name} · ${dependency.state}` : name;
  }).join(", ") || "No earlier part";
  const parkedNote = part.state === "PARKED"
    ? `<p class="parked-next">This part failed twice. Read the reason, then fix the plan or start it again.</p>
      <p>${escape(part.reason)}</p>` : "";
  return `${parkedNote}<h3 id="part-detail-title">${escape(part.name)}</h3>
    <p>${escape(partDescriptions[part.name])}</p>
    <dl class="part-facts">
      <div><dt>Helper</dt><dd>${worker}</dd></div>
      <div><dt>Last gate word</dt><dd>${gateWord}</dd></div>
      ${parkedNote ? "" : `<div><dt>Reason</dt><dd>${escape(part.reason)}</dd></div>`}
      <div><dt>Needs</dt><dd>${escape(needs)}</dd></div>
    </dl>`;
}

function paintNow(job) {
  const header = byId("now-header");
  const grid = byId("now-grid");
  header.classList.toggle("has-action", job?.state !== "PARKED");
  if (!job) {
    header.innerHTML = `<div><h1 id="now-title" tabindex="-1">Nothing is running.</h1>
      <p>Start with what you want built.</p></div><a class="action" href="#start">Start a job</a>`;
    grid.innerHTML = `<section class="parts-field"><h2>Parts</h2><p>Parts appear here when there’s a job.</p></section>`;
    return;
  }

  const parts = orderedParts(job.parts);
  const passed = parts.filter(part => part.state === "PASSED").length;
  console.assert(passed === job.passed && parts.length === job.tasks, "The parts must match the job totals.");

  const parked = parts.find(part => part.state === "PARKED");
  const headline = parked ? `${parked.name} is parked.` : `${passed} of ${parts.length} parts passed.`;
  const lastUpdate = job.quiet_minutes ? `${job.quiet_minutes} minutes ago` : "just now";
  const action = parked ? "" : '<a class="action" href="#start">Start a job</a>';
  const cause = rankedCauses(job)[0];
  const minutesAgo = cause ? (Date.parse(job.snapshot) - Date.parse(cause.last)) / 60000 : 0;
  const causeSummary = cause
    ? `${cause.cause}, ${cause.count} ${cause.count === 1 ? "time" : "times"}, last ${minutesAgo} minutes ago.`
    : "No causes recorded for this job.";

  header.innerHTML = `<div><h1 id="now-title" tabindex="-1">${escape(headline)}</h1>
    <p>Last update ${lastUpdate}</p></div>${action}`;
  grid.innerHTML = `
    <section class="parts-field now-field" aria-labelledby="parts-title">
      <div class="field-heading">
        <h2 id="parts-title">${escape(job.job)}</h2>
        ${parts.some(part => ["building", "PASSED"].includes(part.state))
          ? '<button type="button" class="text-action" id="play-kernels" aria-label="Play part movement">Play</button>' : ""}
      </div>
      <ol class="part-list" role="list" aria-label="Parts in build order">${parts.map(partButton).join("")}</ol>
      <section class="part-detail" id="part-detail" aria-labelledby="part-detail-title" hidden></section>
    </section>
    <div class="now-notes">
      <p><a class="text-action" href="#breaking">Keeps breaking</a> ${escape(causeSummary)}</p>
      <p><a class="text-action" href="#films">Films</a> ${job.state === "DONE"
        ? "The converter film is ready." : "A film appears when the job is done."}</p>
    </div>`;

  const detail = byId("part-detail");
  let openButton = null;
  let reveal;
  function openPart(button, part, animate = false) {
    const close = openButton === button;
    openButton?.setAttribute("aria-expanded", "false");
    reveal?.cancel();
    if (close) {
      detail.hidden = true;
      openButton = null;
      return;
    }
    detail.innerHTML = partFacts(part, parts);
    detail.hidden = false;
    if (animate && !reducedMotion.matches) {
      const kernel = button.querySelector(".kernel-mark").getBoundingClientRect();
      const panel = detail.getBoundingClientRect();
      const origin = kernel.left + kernel.width / 2 - panel.left;
      const rise = kernel.bottom - panel.top;
      reveal = detail.animate([
        { transformOrigin: `${origin}px top`, transform: `translateY(${rise}px) scale(.14, .08)`, opacity: .55 },
        { transformOrigin: `${origin}px top`, transform: "none", opacity: 1 }
      ], { duration: 380, easing: "cubic-bezier(.19, 1, .31, 1)" });
    }
    button.setAttribute("aria-expanded", "true");
    openButton = button;
  }

  parts.forEach((part, index) => {
    const button = byId(`part-${index}`);
    button.addEventListener("click", () => openPart(button, part, true));
  });

  if (parked) openPart(byId(`part-${parts.indexOf(parked)}`), parked);

  byId("play-kernels")?.addEventListener("click", event => {
    if (kernelTimer !== undefined) return;
    grid.querySelector(".part-list").classList.add("replay");
    event.currentTarget.setAttribute("aria-label", "Playing part movement");
    kernelTimer = window.setTimeout(stopKernelReplay, 975);
  });
}

function rankedCauses(job) {
  return [...(job?.blockers ?? [])].sort((first, second) =>
    second.count - first.count || second.last.localeCompare(first.last));
}

function paintCauses(job) {
  const date = new Intl.DateTimeFormat("en", {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit"
  });
  byId("break-scope").textContent = job?.job ?? "No job in this view.";
  const causes = rankedCauses(job);
  byId("cause-list").innerHTML = causes.length ? `<ol class="causes">${causes.map(blocker => {
    const last = date.format(new Date(blocker.last));
    return `<li>
      <div class="cause-pile" aria-hidden="true">${partMark("REFUSED").repeat(blocker.count)}</div>
      <div class="cause-facts">
        <p><strong>${escape(blocker.cause)}</strong> <span class="times">${blocker.count} ${blocker.count === 1 ? "time" : "times"}</span></p>
        <time class="meta" datetime="${escape(blocker.last)}">Last seen ${escape(last)}</time>
      </div>
    </li>`;
  }).join("")}</ol>` : "<p>No causes recorded here.</p>";
}

const frames = [
  { fahrenheit: 32, celsius: 0 },
  { fahrenheit: 68, celsius: 20 },
  { fahrenheit: 212, celsius: 100 }
];
let frame = 0;
let filmTimer;
let filmEnded = false;

function showFrame() {
  const { fahrenheit, celsius } = frames[frame];
  byId("fahrenheit").textContent = `${fahrenheit} °F`;
  byId("celsius").textContent = `${celsius} °C`;
  byId("film-caption").textContent = `${fahrenheit} °F converts to ${celsius} °C.`;
}

function pauseFilm() {
  window.clearTimeout(filmTimer);
  filmTimer = undefined;
  byId("film-play").textContent = "Play";
}

function nextFrame() {
  if (frame === frames.length - 1) {
    filmEnded = true;
    pauseFilm();
    return;
  }
  frame += 1;
  showFrame();
  filmTimer = window.setTimeout(nextFrame, 2200);
}

byId("film-play").addEventListener("click", () => {
  if (filmTimer !== undefined) {
    pauseFilm();
    return;
  }
  if (filmEnded) {
    frame = 0;
    filmEnded = false;
    showFrame();
  }
  byId("film-play").textContent = "Pause";
  filmTimer = window.setTimeout(nextFrame, 2200);
});

byId("looks-right").addEventListener("click", () => {
  byId("looks-right").setAttribute("aria-pressed", "true");
  byId("change-film").setAttribute("aria-expanded", "false");
  byId("change-form").hidden = true;
  byId("review-feedback").textContent = "Marked “Looks right” in this example.";
});

byId("change-film").addEventListener("click", () => {
  const form = byId("change-form");
  form.hidden = !form.hidden;
  byId("change-film").setAttribute("aria-expanded", String(!form.hidden));
  if (!form.hidden) byId("film-note").focus();
});

byId("change-form").addEventListener("submit", event => {
  event.preventDefault();
  const note = byId("film-note").value.trim();
  if (!note) {
    byId("review-feedback").textContent = "Say what should change.";
    byId("film-note").focus();
    return;
  }
  byId("looks-right").setAttribute("aria-pressed", "false");
  byId("change-film").setAttribute("aria-expanded", "false");
  byId("change-form").hidden = true;
  byId("review-feedback").textContent = `Change noted here. ${note}`;
  byId("change-film").focus();
});

const planForm = byId("plan-form");
const build = byId("plan-build");
const check = byId("plan-test");
const readback = byId("readback");
const draft = byId("plan-draft");

function clearPlanError() {
  byId("plan-error").textContent = "";
  build.removeAttribute("aria-invalid");
}

planForm.addEventListener("input", clearPlanError);
byId("sample-plan").addEventListener("click", () => {
  build.value = factory.jobs[0].parts.map(part => part.name).join("\n");
  check.value = "32 °F gives 0 °C.\nRead 20 and °C.\nShow 68 °F.";
  planForm.requestSubmit();
});

planForm.addEventListener("submit", event => {
  event.preventDefault();
  clearPlanError();
  if (!build.value.trim()) {
    build.setAttribute("aria-invalid", "true");
    byId("plan-error").textContent = "Write what you want built.";
    build.focus();
    return;
  }

  const tests = check.value.split("\n");
  const names = build.value.split("\n");
  if (tests.some((test, index) => test.trim() && !names[index]?.trim())) {
    byId("plan-error").textContent = "Give each test a part on the same line.";
    check.focus();
    return;
  }
  const parts = names.map((name, index) => ({
    name: name.trim(),
    test: tests[index]?.trim()
  })).filter(part => part.name);
  byId("plan-parts").innerHTML = parts.map(part => `<li>
    ${partMark(part.test ? "waiting" : "REFUSED")}
    <strong>${part.name === "Convert temperatures" ? 'Convert<span class="long-name"> temperatures</span>' : escape(part.name)}</strong>
    <p>${part.test ? escape(part.test) : "How will you know this works?"}</p>
  </li>`).join("");
  byId("go").disabled = parts.some(part => !part.test);
  draft.hidden = true;
  readback.hidden = false;
  byId("readback-title").focus();
});

byId("edit-plan").addEventListener("click", () => {
  readback.hidden = true;
  draft.hidden = false;
  build.focus();
});

byId("go").addEventListener("click", () => {
  byId("readback-title").textContent = "Preview finished";
  byId("readback-actions").hidden = true;
  byId("new-plan").hidden = false;
  byId("start-feedback").textContent = "Nothing started. To start a real job, talk to Dot.";
  byId("readback-title").focus();
});

byId("new-plan").addEventListener("click", () => {
  planForm.reset();
  byId("readback-title").textContent = "Read your plan back";
  byId("start-feedback").textContent = "";
  byId("readback-actions").hidden = false;
  byId("new-plan").hidden = true;
  readback.hidden = true;
  draft.hidden = false;
  build.focus();
});

function paintExample() {
  stopKernelReplay();
  const job = factory.jobs[example.value];
  paintNow(job);
  paintCauses(job);
  pauseFilm();
  frame = 0;
  filmEnded = false;
  showFrame();
  const ready = job?.state === "DONE";
  byId("film-content").hidden = !ready;
  byId("no-film").hidden = ready;
  byId("film-scope").textContent = ready ? "Example film" : "";
}

function showView(focusTitle) {
  const current = views.find(view => `#${view.id}` === window.location.hash) ?? views[0];
  for (const view of views) view.hidden = view !== current;
  for (const link of navigation) {
    if (link.hash === `#${current.id}`) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  if (current.id !== "films") pauseFilm();
  if (current.id !== "now") stopKernelReplay();
  if (focusTitle) {
    byId("main").scrollTop = 0;
    window.scrollTo(0, 0);
    current.querySelector("h1").focus({ preventScroll: true });
  }
}

example.addEventListener("change", paintExample);
window.addEventListener("hashchange", () => showView(true));
paintExample();
showView(false);
