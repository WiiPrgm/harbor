"use strict";
let names = null, played = null, days = 1;
const $ = id => document.getElementById(id);

function post(path, message) {
  return fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(message)});
}

function build(screens) {
  document.getElementById("screens").replaceChildren(...screens.map(s => {
    const card = document.getElementById("screen").content.cloneNode(true);
    card.querySelector("h2").textContent = s.name;
    const frame = card.querySelector("iframe");
    frame.src = "/" + s.number;
    frame.title = s.name;
    card.querySelector(".pad").setAttribute("aria-label", "Controller for " + s.name);
    for (const b of card.querySelectorAll("button")) b.addEventListener("click", () =>
      post("/api/key", {screen: s.number, key: b.dataset.key}));
    return card;
  }));
}

function drawGames(g) {
  $("count").textContent = `${g.shown} of ${g.games} games are in the menu. ` + (g.checked
    ? `The drive was read at ${g.checked}.` : "The drive hasn't been read yet.");
  $("notes").replaceChildren(...g.notes.map(text => Object.assign(document.createElement("li"), {textContent: text})));
  $("notes").hidden = !g.notes.length;
}

const time = seconds => seconds < 3600 ? `${Math.round(seconds / 60)} min` : `${Math.floor(seconds / 3600)} h ${Math.round(seconds % 3600 / 60)} min`;
const times = (n, one, more) => `${n} ${n === 1 ? one : more}`;

function fill(id, rows) {           // rows of [text, class]
  $(id).replaceChildren(...rows.map(cells => {
    const tr = document.createElement("tr");
    tr.append(...cells.map(([textContent, className = ""]) => Object.assign(document.createElement("td"), {textContent, className})));
    return tr;
  }));
}

async function drawHistory() {
  for (const b of document.querySelectorAll(".choice button")) b.setAttribute("aria-pressed", Number(b.dataset.days) === days);
  const h = await (await fetch("/api/history?days=" + days)).json();
  $("totals").textContent = !h.plays ? "Nothing was played." : `${times(h.plays, "game", "games")} played for ${time(h.seconds)}, `
    + `with play time ordered ${times(h.orders, "time", "times")}. ` + h.screens.map(s => `${s.name}: ${s.plays}`).join(", ") + ".";
  document.querySelector("#history .tables").hidden = !h.plays;
  fill("played", h.games.map(g => [[g.name], [g.plays, "n"], [time(g.seconds), "n"]]));
  fill("last", h.last.map(p => [[p.time], [p.screen], [p.title], [time(p.seconds), "n"], [p.reason]]));
}

for (const b of document.querySelectorAll(".choice button")) b.addEventListener("click", () => {
  days = Number(b.dataset.days);
  drawHistory();
});
$("check").addEventListener("click", () => post("/api/check", {}));

new EventSource("/events").onmessage = e => {
  const all = JSON.parse(e.data), log = $("log");
  const now = all.run + JSON.stringify(all.screens.map(s => s.name));
  if (names !== now) build(all.screens);
  names = now;
  const s = all.settings;
  $("settings").textContent = s.problem ? " · harbor.toml has a mistake, see the log" : s.waiting.length ? ` · new ones wait for ${s.waiting.join(" and ")}` : "";
  for (const what of ["gamecube", "keyserver"]) $(what).textContent = all[what];
  drawGames(all.games);
  if (played !== all.run + all.history) drawHistory();
  played = all.run + all.history;
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.textContent = all.log.join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
};
