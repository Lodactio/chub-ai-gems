"use strict";
const $ = (id) => document.getElementById(id);
const params = new URLSearchParams(location.search);
const home = location.pathname === "/";
const catalogMode = params.get("source") === "catalog";
// The card source's display name, from GEMS_SOURCE on the server (default Chub).
const SOURCE = document.body.dataset.source || "Chub";
// The counts that source reports; the others are hidden rather than shown as 0.
const COUNTS = new Set(
  (document.body.dataset.counts || "favorites,chats,messages,downloads").split(","),
);
const form = $("search"),
  advanced = $("advanced");
let view =
  localStorage.getItem("gem-view") === "research" ? "research" : "gallery";
let token,
  generation = 0,
  version = params.get("version"),
  loaded = [],
  total = 0,
  fetching = false;
let heroIndex = 0;
let controller = new AbortController();
const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
};
function link(text, href, cls) {
  const a = el("a", text, cls);
  a.href = href;
  return a;
}
function button(text, fn, cls) {
  const b = el("button", text, cls);
  b.type = "button";
  b.onclick = fn;
  return b;
}
function searchURL(p) {
  return "/search?" + p;
}
function cardURL(c) {
  // Sources give each card its url; records stored before sources existed are Chub's.
  return (
    c.url ||
    "https://chub.ai/characters/" +
      c.author_path.split("/").map(encodeURIComponent).join("/")
  );
}
function art(c, cls = "portrait") {
  const fallback = el("span", "◇", cls + " placeholder");
  fallback.setAttribute("aria-hidden", "true");
  if (!/^https?:\/\//i.test(c.avatar_url || "")) return fallback;
  const img = el("img", undefined, cls);
  img.alt = "";
  img.loading = cls === "portrait" ? "lazy" : "eager";
  img.onerror = () => img.replaceWith(fallback);
  img.src = c.avatar_url;
  return img;
}
function signals(c, classed) {
  // Depth and conversion, leaving out any the card's source cannot score.
  const out = [];
  if (c.smoothed_depth != null)
    out.push(
      el("span", "Depth " + c.smoothed_depth.toFixed(1), classed && "depth"),
    );
  if (c.smoothed_conversion != null)
    out.push(
      el(
        "span",
        "Conv " + Math.round(c.smoothed_conversion * 100) + "%",
        classed && "conv",
      ),
    );
  return out;
}
function metrics(c) {
  const m = el("div", undefined, "metrics");
  m.append(el("span", "◆ " + c.gem_score.toFixed(1)), ...signals(c));
  m.firstChild.title = "Gem Score";
  return m;
}
const RARITY = {
  Gold: ["⭐", "High Gem Score"],
  Sapphire: ["💠", "Unusually deep conversations"],
  Rose: ["💗", "Exceptional favorite conversion"],
  Prismatic: ["🌟", "Several shiny signals at once"],
};
function fmt(n) {
  n = Number(n) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
  return String(n);
}
function stats(c) {
  const s = el("div", undefined, "stats");
  // Up to three counts the source reports (favorites, chats, messages on Chub).
  const counts = [
    ["favorites", "fav", "♥ ", "Favorites"],
    ["chats", "chat", "💬 ", "Chats"],
    ["messages", "msg", "✉ ", "Messages"],
    ["downloads", "dl", "⤓ ", "Downloads"],
  ]
    .filter(([key]) => COUNTS.has(key))
    .slice(0, 3)
    .map(([key, cls, icon, title]) => [cls, icon + fmt(c[key]), title]);
  for (const [cls, text, title] of [
    ...counts,
    ["age", c.days_old == null ? "" : c.days_old + "d", "Days since creation"],
  ]) {
    if (!text) continue;
    const span = el("span", text, cls);
    span.title = title;
    s.append(span);
  }
  return s;
}
function badge(c) {
  const shiny = RARITY[c.rarity];
  if (!shiny) return [];
  const b = el("span", shiny[0], "badge");
  b.title = c.rarity + " · " + shiny[1];
  b.setAttribute("aria-label", c.rarity);
  return [b];
}
function authorSearch(name) {
  const p = contentParams();
  p.set("username", name);
  return searchURL(p);
}
function authorCard(c) {
  // An author tile: their best card's art, combined stats; opens their search.
  const a = link("", authorSearch(c.author), "card author");
  a.dataset.rarity = c.rarity;
  a.title = "Search all cards by @" + c.author;
  const figure = el("div", undefined, "art"),
    gem = el("span", "◆ " + c.gem_score.toFixed(1), "gem");
  gem.title = "Author Gem Score";
  figure.append(art(c), gem, ...badge(c));
  const shown = el("div", undefined, "metrics");
  shown.append(...signals(c, true));
  const info = el("div", undefined, "info");
  info.append(
    el("strong", "@" + c.author),
    el("div", c.card_count + " cards in catalog", "by"),
    shown,
    stats({ ...c, days_old: null }),
  );
  a.append(figure, info);
  return a;
}
function card(c, research) {
  if (c.kind === "author") return authorCard(c);
  const a = link("", cardURL(c), "card");
  a.dataset.rarity = c.rarity;
  const figure = el("div", undefined, "art"),
    gem = el("span", "◆ " + c.gem_score.toFixed(1), "gem");
  gem.title = "Gem Score";
  figure.append(art(c), gem, ...badge(c));
  const shown = el("div", undefined, "metrics");
  shown.append(...signals(c, true));
  const info = el("div", undefined, "info");
  if (research) info.append(el("small", c.rarity));
  info.append(
    el("strong", c.name),
    el("div", "by " + c.author, "by"),
    shown,
    stats(c),
  );
  if (research) {
    for (const [name, value] of [
      ["Depth", c.norm_depth],
      ["Conversion", c.norm_conv],
    ]) {
      if (value == null) continue; // the source cannot score this signal
      const label = el("label", name, "signal"),
        bar = el("meter");
      bar.max = Math.max(3, value);
      bar.value = value;
      label.append(bar);
      info.append(label);
    }
    if (c.tagline) info.append(el("p", c.tagline));
    info.append(
      el(
        "p",
        [
          ...(COUNTS.has("downloads") ? [fmt(c.downloads) + " downloads"] : []),
          c.created_at
            ? "Created " + String(c.created_at).slice(0, 10)
            : "Age unknown",
        ].join(" · "),
      ),
    );
    if (c.found_in?.length)
      info.append(el("p", "Pools · " + c.found_in.join(", ")));
    if (c.last_seen)
      info.append(
        el(
          "p",
          c.engagement_refreshed
            ? "Metrics observed " +
                new Date(c.engagement_refreshed * 1000).toLocaleDateString()
            : "Metric freshness unknown",
        ),
      );
  }
  const chips = el("div", undefined, "tokens");
  (c.topics || [])
    .slice(0, research ? undefined : 2)
    .forEach((t) => chips.append(el("span", t)));
  info.append(chips);
  a.append(figure, info);
  return a;
}
function contentParams() {
  return new URLSearchParams({
    nsfw: params.get("nsfw") || localStorage.getItem("gem-content") || "true",
  });
}
function related(key, value) {
  const p = contentParams();
  p.set("source", "catalog");
  p.set(key, value);
  if (version) p.set("version", version);
  return searchURL(p);
}
function feature(heroes) {
  const panel = $("feature");
  panel.replaceChildren();
  if (!heroes.length) {
    const box = el("div", undefined, "empty");
    box.append(
      el("h1", "Discover character gems"),
      el(
        "p",
        "No featured cards yet. Discovery searches and each completed search add cards to the catalog.",
      ),
      button("Search " + SOURCE, () => form.requestSubmit(), "primary"),
    );
    panel.append(box);
    return;
  }
  const c = heroes[heroIndex],
    hero = el("article", undefined, "hero"),
    body = el("div", undefined, "copy"),
    show = (step) => {
      heroIndex = (heroIndex + step + heroes.length) % heroes.length;
      feature(heroes);
    };
  hero.dataset.rarity = c.rarity;
  const label = el("small", "Featured gem · ", "eyebrow");
  label.append(el("span", c.rarity, "rarity"));
  body.append(
    label,
    el("h1", c.name),
    el("div", "by " + c.author, "by"),
    el("p", c.tagline),
    metrics(c),
    stats(c),
    el("small", "Selected from the highest catalog scores", "note"),
  );
  const actions = el("div", undefined, "actions");
  actions.append(link("Open on " + SOURCE + " ↗", cardURL(c), "action primary"));
  if (heroes.length > 1) {
    actions.append(button("Next gem →", () => show(1), "next"));
    const dots = el("div", undefined, "dots");
    heroes.forEach((h, i) => {
      const dot = button("", () => show(i - heroIndex), "dot");
      dot.dataset.rarity = h.rarity;
      dot.setAttribute("aria-label", "Featured gem " + (i + 1) + ": " + h.name);
      if (i === heroIndex) dot.setAttribute("aria-current", "true");
      dots.append(dot);
    });
    actions.append(dots);
    // Swipe between featured gems on touch screens.
    let start = null;
    hero.addEventListener(
      "touchstart",
      (e) => (start = e.touches[0]),
      { passive: true },
    );
    hero.addEventListener("touchend", (e) => {
      if (!start) return;
      const end = e.changedTouches[0],
        dx = end.clientX - start.clientX,
        dy = end.clientY - start.clientY;
      start = null;
      if (Math.abs(dx) > 50 && Math.abs(dx) > 1.5 * Math.abs(dy))
        show(dx < 0 ? 1 : -1);
    });
  }
  body.append(actions);
  const figure = el("div", undefined, "art");
  figure.append(art(c), ...badge(c));
  hero.append(art(c, "backdrop"), body, figure);
  panel.append(hero);
}
async function json(url, opts) {
  const response = await fetch(url, { signal: controller.signal, ...opts });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Request failed. Please retry.");
    error.status = response.status;
    throw error;
  }
  return data;
}
async function discover() {
  const d = await json("/api/discovery?" + contentParams());
  version = d.version;
  feature(d.heroes);
  for (const t of d.tags)
    $("tags").append(link(t, related("topics", t), "tag"));
  if (d.tags.length > 5) {
    const expand = button(
      "More tags",
      () => {
        const expanded = $("tags").classList.toggle("expanded");
        expand.setAttribute("aria-expanded", expanded);
        expand.textContent = expanded ? "Fewer tags" : "More tags";
      },
      "tag tag-toggle",
    );
    expand.setAttribute("aria-expanded", "false");
    $("tags").prepend(expand);
  }
  for (const row of d.rows) {
    const rail = el("section", undefined, "rail"),
      head = el("div", undefined, "heading"),
      label = el("div");
    label.append(el("h2", row.title), el("p", row.reason));
    const track = el("div", undefined, "track"),
      actions = el("div", undefined, "actions");
    for (const [text, dir] of [
      ["‹", -1],
      ["›", 1],
    ]) {
      const b = button(
        text,
        () => track.scrollBy({ left: dir * track.clientWidth * 0.8 }),
        "scroll",
      );
      b.setAttribute(
        "aria-label",
        "Scroll " + row.title + (dir > 0 ? " right" : " left"),
      );
      actions.append(b);
    }
    actions.append(link("See all →", related("row", row.id)));
    head.append(label, actions);
    row.cards.forEach((c) => track.append(card(c, false)));
    rail.append(head, track);
    $("sections").append(rail);
  }
}
function renderGrid() {
  $("grid").className = view;
  $("grid").replaceChildren(
    ...loaded.slice(0, visible).map((c) => card(c, view === "research")),
  );
  $("more").hidden = visible >= total;
  document
    .querySelectorAll("[data-view]")
    .forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === view));
}
let visible = 0;
async function more() {
  if (fetching || visible >= total) return;
  fetching = true;
  try {
    if (catalogMode && visible >= loaded.length) {
      const p = new URLSearchParams(params);
      p.set("nsfw", contentParams().get("nsfw"));
      p.set("offset", loaded.length);
      p.set("version", version);
      let d;
      try {
        d = await json("/api/catalog?" + p);
      } catch (error) {
        if (error.status !== 410) throw error;
        // The snapshot was replaced while scrolling: continue from the
        // current one, skipping cards already shown.
        p.delete("version");
        d = await json("/api/catalog?" + p);
        version = d.version;
        total = d.total;
      }
      const seen = new Set(loaded.map((c) => c.author_path));
      loaded.push(...d.results.filter((c) => !seen.has(c.author_path)));
    }
    const start = visible;
    visible = Math.min(loaded.length, visible + 48);
    $("grid").append(
      ...loaded.slice(start, visible).map((c) => card(c, view === "research")),
    );
    $("more").hidden = visible >= total;
  } catch (e) {
    failure(e);
  } finally {
    fetching = false;
  }
}
function detach() {
  generation++;
  if (token)
    fetch("/api/search/" + token, { method: "DELETE", keepalive: true }).catch(
      () => {},
    );
  token = null;
  $("cancel").hidden = true;
}
function failure(e) {
  if (e.name === "AbortError") return;
  $("feature").classList.remove("skeleton");
  $("status").replaceChildren(
    el("span", e.message + " "),
    button("Retry", () => {
      const url = new URL(location.href);
      url.searchParams.delete("version");
      location.assign(url);
    }),
  );
}
async function results() {
  $("results").hidden = false;
  let data;
  const p = new URLSearchParams(params);
  if (!p.has("nsfw")) p.set("nsfw", contentParams().get("nsfw"));
  const id = generation;
  if (catalogMode) {
    try {
      data = await json("/api/catalog?" + p);
    } catch (error) {
      if (!p.has("version") || error.status !== 410) throw error;
      p.delete("version");
      data = await json("/api/catalog?" + p);
    }
  } else {
    data = await json("/api/search?" + p, { method: "POST" });
    if (id !== generation) {
      if (data.token)
        fetch("/api/search/" + data.token, {
          method: "DELETE",
          keepalive: true,
        });
      return;
    }
    if (data.token) {
      token = data.token;
      $("cancel").hidden = false;
      while (id === generation) {
        data = await json("/api/search/" + token);
        if (id !== generation) return;
        if (data.state === "completed") break;
        if (["expired", "failed", "cancelled"].includes(data.state))
          throw new Error(data.error || "Search " + data.state);
        $("status").textContent =
          data.state === "queued"
            ? "Queued · position " + data.position
            : data.state === "cooldown"
              ? SOURCE + " cooldown · " + data.retry_after + "s"
              : "Searching · " +
                data.pages +
                " of " +
                data.total_pages +
                " pages";
        await new Promise((resolve) =>
          setTimeout(resolve, data.state === "queued" ? 1800 : 1000),
        );
      }
      if (id !== generation) return;
      detach();
    }
  }
  version = data.version;
  loaded = data.results;
  total = data.total;
  visible = Math.min(48, loaded.length);
  $("source").textContent = catalogMode
    ? "Discovery catalog"
    : data.source || SOURCE + " search";
  $("title").textContent =
    data.title ||
    (params.get("username")
      ? "Cards by @" + params.get("username")
      : params.get("query")
        ? "Results for “" + params.get("query") + "”"
        : "Search results");
  $("stats").textContent =
    total +
    (params.get("row") === "authors" ? " authors · " : " cards · ") +
    (catalogMode
      ? params.get("row") === "authors"
        ? "Authors with 4+ catalog cards · Scored against other authors"
        : "Scores from each card's latest search"
      : data.pool_size_raw +
        " pool entries · " +
        data.pool_size_unique +
        " unique · Search-relative scores") +
    (data.stale ? " · Stale cache" : "");
  if (catalogMode) {
    const p = new URLSearchParams(params);
    for (const k of ["row", "source", "version"]) p.delete(k);
    // A topic row's own search (its tags, query and exclusions): filters added
    // on this page stay, and tags are combined.
    for (const [k, v] of Object.entries(data.search || {})) {
      if (k === "topics" && p.get(k))
        p.set(k, [...new Set([...v.split(","), ...p.get(k).split(",")])].join(","));
      else if (!p.get(k)) p.set(k, v);
    }
    $("stats").append(" · ", link("Search all " + SOURCE + " ↗", searchURL(p)));
  }
  $("status").textContent = total
    ? ""
    : "No matching cards. Try removing a filter or searching a different tag.";
  renderGrid();
}
for (const b of document.querySelectorAll("[data-view]"))
  b.onclick = () => {
    view = b.dataset.view;
    localStorage.setItem("gem-view", view);
    renderGrid();
  };
function fill() {
  for (const field of [...form.elements, ...advanced.elements]) {
    if (field.name)
      field.value =
        params.get(field.name) ??
        (field.name === "nsfw"
          ? contentParams().get("nsfw")
          : field.name === "inclusive_or"
            ? "true"
            : "");
  }
}
fill();
function navigate(p) {
  p.delete("version");
  p.delete("offset");
  location.assign(searchURL(p));
}
form.onsubmit = (e) => {
  e.preventDefault();
  const p = new URLSearchParams(params);
  for (const [k, v] of new FormData(form)) v ? p.set(k, v) : p.delete(k);
  p.set("nsfw", contentParams().get("nsfw"));
  navigate(p);
};
$("filters").onclick = () => {
  fill();
  $("drawer").showModal();
};
$("close").onclick = () => $("drawer").close();
advanced.onsubmit = (e) => {
  e.preventDefault();
  const p = new URLSearchParams(params);
  for (const [k, v] of [...new FormData(form), ...new FormData(advanced)])
    v ? p.set(k, v) : p.delete(k);
  localStorage.setItem("gem-content", p.get("nsfw"));
  if (
    home &&
    !p.get("query") &&
    !p.get("topics") &&
    !p.get("exclude_tags") &&
    ![...p.keys()].some((k) => k.startsWith("min_") || k.startsWith("max_"))
  )
    location.assign("/?nsfw=" + p.get("nsfw"));
  else navigate(p);
};
const labelFor = {
  min_favs: "Favorites ≥ ",
  min_chats: "Chats ≥ ",
  min_msgs: "Messages ≥ ",
  username: "@",
  min_days_ago: "Days ≥ ",
  max_days_ago: "Days ≤ ",
  query: "",
  sort: "Sort · ",
  nsfw: "Content · ",
  inclusive_or: "Tag matching · ",
};
for (const [k, v] of params) {
  if (
    ["source", "row", "version", "offset"].includes(k) ||
    !v ||
    (["nsfw", "inclusive_or"].includes(k) && v === "true")
  )
    continue;
  const list = ["topics", "exclude_tags"].includes(k);
  for (const value of list
    ? v
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean)
    : [v]) {
    const name = list
      ? (k === "topics" ? "+ " : "− ") + value
      : (labelFor[k] || "") +
        ({ nsfw: "Safe", inclusive_or: "All" }[k] || value);
    $("chips").append(
      button(
        name + " ×",
        () => {
          const p = new URLSearchParams(params);
          p.delete(k);
          if (list) {
            const rest = v.split(",").filter((t) => t.trim() !== value);
            if (rest.length) p.set(k, rest.join(","));
          }
          if (k === "nsfw") {
            p.set("nsfw", "true");
            localStorage.setItem("gem-content", "true");
          }
          navigate(p);
        },
        "chip",
      ),
    );
  }
}
if ($("chips").childElementCount) {
  const clean = contentParams();
  for (const k of ["source", "row"])
    if (params.has(k)) clean.set(k, params.get(k));
  $("chips").append(link("Clear all", searchURL(clean), "tag"));
}
$("more").onclick = more;
new IntersectionObserver(
  (entries) => {
    if (entries[0].isIntersecting) more();
  },
  { rootMargin: "160px" },
).observe($("more"));
$("cancel").onclick = () => {
  detach();
  $("feature").classList.remove("skeleton");
  $("status").replaceChildren(
    "Search cancelled. ",
    button("Retry", () => location.reload()),
  );
};
window.addEventListener("pagehide", () => {
  history.replaceState({ scroll: window.scrollY, count: visible }, "");
  detach();
  controller.abort();
});
window.addEventListener("pageshow", (e) => {
  if (e.persisted) controller = new AbortController();
  if (e.persisted && !home && !loaded.length) location.reload();
});
$("feature").classList.add("skeleton");
(home ? discover() : results())
  .catch((e) => {
    detach();
    failure(e);
  })
  .finally(async () => {
    $("feature").classList.remove("skeleton");
    const saved = history.state;
    if (
      saved &&
      performance.getEntriesByType("navigation")[0]?.type === "back_forward"
    ) {
      while (visible < Math.min(saved.count, total)) {
        const before = visible;
        await more();
        if (before === visible) break;
      }
      window.scrollTo(0, saved.scroll);
    }
  });
