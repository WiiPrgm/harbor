"use strict";
let run = null;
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

$("check").addEventListener("click", () => post("/api/check", {}));

new EventSource("/events").onmessage = e => {
  const all = JSON.parse(e.data), log = $("log");
  if (run !== all.run) build(all.screens);
  run = all.run;
  for (const what of ["gamecube", "keyserver"]) $(what).textContent = all[what];
  drawGames(all.games);
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.textContent = all.log.join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
};
