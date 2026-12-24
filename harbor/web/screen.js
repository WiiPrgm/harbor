"use strict";
// Draws one screen. All decisions are made in harbor/screen.py; this page shows the state it gets and sends back keys.
const NUMBER = Number(location.pathname.slice(1)), PER_PAGE = 6;
const HUES = [214, 262, 145, 24, 350, 190, 45, 300];
// What is visible in each state: a popup lies over the order screen
const LAYERS = {browse: ["browse"], info: ["info"], loading: ["info", "loading"], playing: ["playing"],
                attract: ["attract"], quit: ["info", "quit"], timeup: ["info", "timeup"], error: ["info", "error"]};
const KEYS = {ArrowUp: "up", ArrowDown: "down", ArrowLeft: "left", ArrowRight: "right", Enter: "a", a: "a", Escape: "b",
              Backspace: "b", b: "b", m: "menu"};
const $ = id => document.getElementById(id);
let menu = null, run = null, latest = null;

function element(tag, className, text) {
  const e = document.createElement(tag);
  e.className = className;
  e.textContent = text;
  return e;
}

function paint(cover, bank) {
  const game = menu.games[bank];
  cover.classList.toggle("art", !!game.cover);
  cover.style.backgroundImage = game.cover ? `url("${game.cover}")` : "";
  cover.style.backgroundColor = game.cover ? "#000" : `hsl(${HUES[bank % HUES.length]} 52% 40%)`;
  cover.querySelector(".ttl").textContent = game.title;
  cover.querySelector(".esrb").classList.toggle("long", game.rating.length > 1);
  cover.querySelector(".esrb b").textContent = game.rating;
  cover.querySelector(".esrb span").textContent = game.rating_text;
}

// The attract mode: each game gets a new layer that fades in over the last one, with the sides swapped, so that nothing burns in
function show(bank) {
  const stage = $("attract"), last = stage.lastElementChild, game = menu.games[bank];
  if (last.dataset.bank === String(bank)) return;
  const next = last.cloneNode(true), back = next.querySelector(".back");
  next.dataset.bank = bank;
  next.classList.toggle("swapped");
  last.classList.add("leaving");
  paint(next.querySelector(".cover"), bank);
  back.classList.toggle("art", !!game.cover);
  back.style.backgroundImage = game.cover ? `url("${game.cover}")` : "";
  next.style.setProperty("--hue", HUES[bank % HUES.length]);
  next.querySelector("h1").textContent = game.title;
  next.querySelector(".rated").textContent = `${game.rating} · ${game.rating_text}`;
  next.querySelector("p").textContent = game.text;
  next.querySelector(".many").textContent = menu.shown.length;
  stage.append(next);
  while (stage.children.length > 2) stage.firstElementChild.remove();
}

function draw(s) {
  const index = s.selected, game = menu.games[s.game], shown = menu.shown.map(bank => menu.games[bank]);
  const page = Math.floor(index / PER_PAGE), pages = Math.ceil(shown.length / PER_PAGE), start = page * PER_PAGE;
  const layers = game ? LAYERS[s.state] : ["nogames"];
  for (const scr of document.querySelectorAll(".scr")) scr.hidden = !layers.includes(scr.id);
  $("stage").hidden = false;
  if (!game) return;
  if (s.state === "attract") return show(s.game);
  $("attract").lastElementChild.dataset.bank = "";
  for (const cover of document.querySelectorAll(".scr:not(#attract) .cover")) paint(cover, s.game);

  $("rows").replaceChildren(...shown.slice(start, start + PER_PAGE).map((g, i) => {
    const row = element("div", start + i === index ? "prow sel" : "prow", "");
    row.style.top = i * 64 + "px";
    row.append(element("span", "badge", i + 1), element("span", "t", g.title));
    return row;
  }));
  $("screenof").textContent = `Screen ${page + 1} of ${pages}`;
  $("prev").classList.toggle("off", page === 0);
  $("next").classList.toggle("off", page === pages - 1);
  $("prev").querySelector(".n").textContent = page || "";
  $("next").querySelector(".n").textContent = page < pages - 1 ? page + 2 : "";

  $("title").textContent = game.title.toUpperCase();
  $("text").textContent = game.text;
  $("playtime").textContent = menu.play_time;
  $("price").textContent = menu.price;
  $("offer").hidden = !menu.play_time && !menu.price;
  $("prevGame").classList.toggle("off", index === 0);
  $("nextGame").classList.toggle("off", index === shown.length - 1);
  for (const e of document.querySelectorAll(".game")) e.textContent = game.title;
  $("timeleft").textContent = s.minutes === null ? "" : `, with ${s.minutes} minute${s.minutes === 1 ? "" : "s"} of play time left`;
  for (const e of document.querySelectorAll(".answer")) e.textContent = s.answer === null ? "" :
    ` Without an answer the game ends in ${s.answer} minute${s.answer === 1 ? "" : "s"}.`;
  $("again").textContent = `Another ${s.again} minutes` + (menu.price ? `: ${menu.price}` : "") + ".";
  $("secs").textContent = s.left;
  $("bar").style.width = (s.boot - s.left) / s.boot * 100 + "%";
}

function fit() {
  let x = innerWidth / 1280, y = innerHeight / 720;
  if (!menu || !menu.stretch) x = y = Math.min(x, y);
  $("stage").style.transform = `translate(${(innerWidth - 1280 * x) / 2}px, ${(innerHeight - 720 * y) / 2}px) scale(${x}, ${y})`;
}

function press(key) {
  fetch("/api/key", {method: "POST", headers: {"Content-Type": "application/json"},
                     body: JSON.stringify({screen: NUMBER, key})});
}

addEventListener("keydown", e => {
  const key = KEYS[e.key.length === 1 ? e.key.toLowerCase() : e.key];
  if (!key || e.ctrlKey || e.altKey || e.metaKey) return;
  e.preventDefault();
  press(key);
});
addEventListener("resize", fit);

async function update(all) {
  latest = all;
  if (menu.version !== all.games.version) {
    menu = await (await fetch("/api/menu")).json();
    fit();
    if (latest !== all) return;                                         // a newer state came in while the list was loading
  }
  const s = all.screens[NUMBER - 1];
  if (s.game === null || menu.games[s.game]) draw(s);
}

async function main() {
  menu = await (await fetch("/api/menu")).json();
  fit();
  await document.fonts.ready;
  new EventSource("/events").onmessage = e => {
    const all = JSON.parse(e.data);
    if (run !== null && run !== all.run) location.reload();             // harbor was restarted: this page may be an old one
    run = all.run;
    update(all);
  };
}
main().catch(() => setTimeout(() => location.reload(), 2000));          // harbor isn't up yet
