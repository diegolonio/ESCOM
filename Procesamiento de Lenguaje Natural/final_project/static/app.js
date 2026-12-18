"use strict";

const form = document.getElementById("search-form");
const input = document.getElementById("q");
const list = document.getElementById("suggestions");
const results = document.getElementById("results");

let suggestions = [];
let active = -1;
let requestNumber = 0;
let debounce;

// Suggestions

async function updateSuggestions() {
  const text = input.value;
  const thisRequest = ++requestNumber;
  if (!text.trim()) {
    closeSuggestions();
    return;
  }
  try {
    const response = await fetch(`/api/suggest?q=${encodeURIComponent(text)}`);
    const data = await response.json();
    if (thisRequest !== requestNumber) return; // a newer request is on its way
    showSuggestions(data.suggestions);
  } catch {
    closeSuggestions();
  }
}

function showSuggestions(items) {
  suggestions = items;
  active = -1;
  list.replaceChildren();
  items.forEach((item, i) => {
    const li = document.createElement("li");
    li.id = `suggestion-${i}`;
    li.setAttribute("role", "option");
    li.append(item.text.slice(0, item.typed));
    const added = document.createElement("strong");
    added.textContent = item.text.slice(item.typed);
    li.append(added);
    // mousedown instead of click so the input doesn't lose focus first
    li.addEventListener("mousedown", (event) => {
      event.preventDefault();
      accept(i);
    });
    list.append(li);
  });
  list.hidden = items.length === 0;
  input.setAttribute("aria-expanded", String(items.length > 0));
}

function closeSuggestions() {
  clearTimeout(debounce); // a suggestion request still waiting to be sent
  requestNumber++; // and one already sent: its answer is ignored
  suggestions = [];
  active = -1;
  list.hidden = true;
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
}

function highlight(index) {
  active = index;
  [...list.children].forEach((li, i) => li.setAttribute("aria-selected", String(i === active)));
  if (active >= 0) input.setAttribute("aria-activedescendant", `suggestion-${active}`);
  else input.removeAttribute("aria-activedescendant");
}

// Accepting a suggestion adds its word and asks for the next one
function accept(index) {
  input.value = `${suggestions[index].text} `;
  input.focus();
  updateSuggestions();
}

input.addEventListener("input", () => {
  clearTimeout(debounce);
  debounce = setTimeout(updateSuggestions, 80);
});

input.addEventListener("keydown", (event) => {
  const open = !list.hidden && suggestions.length > 0;
  if (event.key === "ArrowDown" && open) {
    event.preventDefault();
    highlight((active + 1) % suggestions.length);
  } else if (event.key === "ArrowUp" && open) {
    event.preventDefault();
    highlight(active <= 0 ? suggestions.length - 1 : active - 1);
  } else if (event.key === "Tab" && open) {
    event.preventDefault();
    accept(Math.max(active, 0));
  } else if (event.key === "Enter" && open && active >= 0) {
    input.value = suggestions[active].text;
  } else if (event.key === "Escape" && open) {
    event.preventDefault(); // a search input clears its text on Escape; here it only closes the list
    closeSuggestions();
  }
});

input.addEventListener("blur", () => setTimeout(closeSuggestions, 100));

// Search

async function search() {
  closeSuggestions();
  const query = input.value.trim();
  if (!query) return;
  history.replaceState(null, "", `?q=${encodeURIComponent(query)}`);

  const response = await fetch(`/api/search?q=${encodeURIComponent(query)}&k=24`);
  const data = await response.json();
  results.replaceChildren(...data.results.map(productCard));
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function productCard(product) {
  const card = element("li", "product");
  card.append(element("h2", "title", product.title));

  const meta = [
    product.brand && `Marca: ${product.brand}`,
    product.color && `Color: ${product.color}`,
  ].filter(Boolean);
  if (meta.length) card.append(element("p", "meta", meta.join(" · ")));

  if (product.description) card.append(element("p", "description", product.description));

  if (product.bullet_points.length) {
    const features = element("ul", "features");
    for (const point of product.bullet_points.slice(0, 4)) {
      const item = element("li", "");
      item.append(element("span", "", point)); // the span is clamped, so the bullet marker isn't cut
      features.append(item);
    }
    card.append(features);
  }
  return card;
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  search();
});

const initialQuery = new URLSearchParams(location.search).get("q");
if (initialQuery) {
  input.value = initialQuery;
  search();
}
