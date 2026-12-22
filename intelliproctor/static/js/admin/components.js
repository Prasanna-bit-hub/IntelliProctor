// /admin/components: every interaction from static/js/ui/, wired to sample data. Nothing here
// changes anything on the server.
import { $, $$, h, setText } from "../lib/dom.js";
import { initHold } from "../ui/hold.js";
import { initMagnetic } from "../ui/magnetic.js";
import { initMenuButton } from "../ui/menu.js";
import { fetchWithProgress, progressButton } from "../ui/progress.js";
import { renderShield } from "../ui/shield.js";
import { handoff, showSkeleton } from "../ui/skeleton.js";
import { initSearchExpand, markMatch } from "../ui/search.js";
import { initPill } from "../ui/tabs.js";
import { initTilt } from "../ui/tilt.js";
import { initToggle } from "../ui/toggle.js";

// 01
for (const button of $$("[data-toggle]")) initToggle(button);

// 02
for (const button of $$(".hold[data-hold]")) {
  const control = initHold(button, {
    onConfirm: () => {
      setText($("#hold-out"), button.dataset.hold);
      setTimeout(() => {
        control.reset();
        setText($("#hold-out"), "");
      }, 1800);
    },
  });
}

// 03
for (const button of $$("[data-magnetic]")) initMagnetic(button);

// 04
const pills = $("#pill-demo");
const pill = initPill(pills);
for (const button of $$("button", pills)) {
  button.addEventListener("click", () => {
    for (const b of $$("button", pills)) b.setAttribute("aria-pressed", String(b === button));
    pill.update();
  });
}

// 05
const card = $("#handoff-demo");
const layer = $(".handoff__skeleton", card);
async function loadCard() {
  showSkeleton(layer);
  await new Promise((resolve) => setTimeout(resolve, 900)); // as if the server took a moment
  await handoff(layer);
}
$("#handoff-again").addEventListener("click", loadCard);
loadCard();

// 06
const pbutton = $("#pb-demo");
const progress = progressButton(pbutton);
pbutton.addEventListener("click", async () => {
  if (pbutton.dataset.state === "progress") return;
  if (pbutton.dataset.state === "done") {
    progress.reset();
    return;
  }
  await progress.start();
  try {
    await fetchWithProgress("/static/models/face_landmarker.task", (f) => progress.report(f),
                            { cache: "no-store" });
    await progress.finish("Ready ✓");
  } catch (err) {
    await progress.fail(err.message);
  }
});

// 07
for (const trigger of $$("[data-menu]")) {
  const who = trigger.getAttribute("aria-label").replace("Actions for ", "");
  const said = (what) => () => setText($("#menu-out"), `${what}: ${who}. (Only on this bench.)`);
  initMenuButton(trigger, () => [
    { label: "Open", onSelect: said("Open") },
    { label: "Download PDF", hint: "PDF", onSelect: said("Download PDF") },
    { separator: true },
    { label: "Resume attempt", onSelect: said("Resume attempt") },
    { label: "Unflag", onSelect: said("Unflag") },
    { label: "Allow retake", onSelect: said("Allow retake") },
    { separator: true },
    { label: "Block", danger: true, hold: true, hint: "Hold", onSelect: said("Blocked") },
    { label: "Delete", danger: true, hold: true, hint: "Hold", onSelect: said("Deleted") },
  ], { label: `Actions for ${who}` });
}

// 08
const PEOPLE = [
  ["Ananya Rao", "CS-2041", "Frontend Developer"],
  ["Kabir Mehta", "CS-2057", "Backend Developer"],
  ["Ishita Nair", "EC-1193", "Data Analyst"],
  ["Rohan Kulkarni", "ME-0874", "Aptitude"],
  ["Sneha Iyer", "CS-2102", "Full-Stack Developer"],
  ["Arjun Das", "IT-3310", "Technical (General)"],
];
const list = $("#search-list");
function showPeople(query = "") {
  const q = query.toLocaleLowerCase();
  const found = PEOPLE.filter((p) => !q || p.join(" ").toLocaleLowerCase().includes(q));
  list.replaceChildren(...(found.length ? found.map(([name, id, track]) => h("li", { class: "search-list__item" },
    h("span", { class: "search-list__name" }, markMatch(name, query)),
    h("span", { class: "label" }, markMatch(id, query)),
    h("span", { class: "muted" }, markMatch(track, query)))) : [h("li", { class: "muted" }, "Nobody matches.")]));
}
initSearchExpand($("#search-demo"), {
  onInput: showPeople,
  siblings: () => $$("#search-row > .button"),
});
if (/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) setText($("#search-shortcut"), "⌘ K");
showPeople();

// 09
for (const root of $$(".tilt")) {
  const unit = $(".tilt__input", root).dataset.unit ?? "";
  initTilt(root, { format: (v) => `${v}${unit}` });
}

// 10
const shields = $$(".shield-slot").map((slot) => renderShield(slot, {
  score: Number(slot.dataset.score), threshold: Number(slot.dataset.threshold),
}));
$("#shield-again").addEventListener("click", () => shields.forEach((shield) => shield.replay()));
