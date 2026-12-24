"use strict";
let run = null;

function build(screens) {
  document.getElementById("screens").replaceChildren(...screens.map(s => {
    const card = document.getElementById("screen").content.cloneNode(true);
    card.querySelector("h2").textContent = s.name;
    const frame = card.querySelector("iframe");
    frame.src = "/" + s.number;
    frame.title = s.name;
    card.querySelector(".pad").setAttribute("aria-label", "Controller for " + s.name);
    for (const b of card.querySelectorAll("button")) b.addEventListener("click", () =>
      fetch("/api/key", {method: "POST", headers: {"Content-Type": "application/json"},
                         body: JSON.stringify({screen: s.number, key: b.dataset.key})}));
    return card;
  }));
}

new EventSource("/events").onmessage = e => {
  const all = JSON.parse(e.data), log = document.getElementById("log");
  if (run !== all.run) build(all.screens);
  run = all.run;
  for (const what of ["gamecube", "keyserver"]) document.getElementById(what).textContent = all[what];
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.textContent = all.log.join("\n");
  if (atEnd) log.scrollTop = log.scrollHeight;
};
