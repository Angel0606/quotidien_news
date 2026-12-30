// Quotidien IA : onglets, filtres de la veille, boutons « Copier », sommaire suivi.
// Sans JavaScript, tout le contenu reste affiché (onglets dépliés, listes complètes).
(() => {
  "use strict";

  // --- Onglets : [data-tabs] > .tabbar a[href="#panneau"] + .tabpanel[id] ----------
  document.querySelectorAll("[data-tabs]").forEach((box) => {
    const links = [...box.querySelectorAll(".tabbar a[href^='#']")];
    const panels = links.map((a) => document.getElementById(a.hash.slice(1))).filter(Boolean);
    if (!panels.length) return;
    box.classList.add("tabs-on");

    const show = (id) => {
      if (!panels.some((p) => p.id === id)) id = panels[0].id;
      links.forEach((a) => a.setAttribute("aria-selected", String(a.hash === "#" + id)));
      panels.forEach((p) => { p.hidden = p.id !== id; });
    };
    const fromHash = () => {
      const target = location.hash.length > 1 && document.getElementById(decodeURIComponent(location.hash.slice(1)));
      const panel = target && target.closest(".tabpanel");
      show(panel ? panel.id : panels[0].id);
      if (target && panel && target !== panel) target.scrollIntoView();
    };
    links.forEach((a) => a.addEventListener("click", (e) => {
      e.preventDefault();
      show(a.hash.slice(1));
      history.replaceState(null, "", a.hash);
    }));
    // Liens internes vers un panneau (ex. « Les 26 articles → »)
    document.querySelectorAll("a[href^='#']").forEach((a) => {
      if (links.includes(a)) return;
      const panel = panels.find((p) => "#" + p.id === a.getAttribute("href"));
      if (panel) a.addEventListener("click", (e) => {
        e.preventDefault();
        show(panel.id);
        history.replaceState(null, "", "#" + panel.id);
        box.scrollIntoView({ block: "start" });
      });
    });
    window.addEventListener("hashchange", fromHash);
    fromHash();
  });

  // --- Boutons « Copier » : <button data-copy="#id"> ----------------------------
  document.querySelectorAll("[data-copy]").forEach((btn) => {
    const source = document.querySelector(btn.dataset.copy);
    if (!source || !navigator.clipboard) return;
    btn.hidden = false;
    btn.addEventListener("click", async () => {
      const label = btn.textContent;
      try {
        await navigator.clipboard.writeText(source.textContent.trim());
        btn.textContent = "Copié ✓";
      } catch {
        btn.textContent = "Copie impossible";
      }
      setTimeout(() => { btn.textContent = label; }, 1800);
    });
  });

  // --- Filtres de la veille : [data-filter] -----------------------------------
  document.querySelectorAll("[data-filter]").forEach((box) => {
    const chips = [...box.querySelectorAll("[data-f]")].filter((el) => el.tagName === "BUTTON");
    const input = box.querySelector("input[type='search']");
    const lists = [...box.querySelectorAll("[data-list]")];
    let current = "all";

    const apply = () => {
      const q = (input ? input.value : "").trim().toLowerCase();
      lists.forEach((list) => {
        const limit = Number(list.dataset.shown) || Infinity;
        let matched = 0;
        list.querySelectorAll(".row-item").forEach((item) => {
          const ok = (current === "all" || (" " + item.dataset.f + " ").includes(" " + current + " "))
            && (!q || item.textContent.toLowerCase().includes(q));
          if (ok) matched += 1;
          item.hidden = !ok || matched > limit;
        });
        const more = list.parentElement.querySelector("[data-more]");
        if (more) {
          const rest = matched - limit;
          more.hidden = !(rest > 0);
          if (rest > 0) more.textContent = `Afficher ${Math.min(rest, 20)} de plus (${rest} restants) ↓`;
        }
        const empty = list.parentElement.querySelector("[data-empty]");
        if (empty) empty.hidden = matched > 0;
      });
    };

    chips.forEach((chip) => chip.addEventListener("click", () => {
      current = chip.dataset.f;
      chips.forEach((c) => c.setAttribute("aria-pressed", String(c === chip)));
      lists.forEach((l) => { if (l.dataset.limit) l.dataset.shown = l.dataset.limit; });
      apply();
    }));
    if (input) input.addEventListener("input", apply);
    lists.forEach((list) => {
      if (list.dataset.limit) list.dataset.shown = list.dataset.limit;
      const more = list.parentElement.querySelector("[data-more]");
      if (more) more.addEventListener("click", () => {
        list.dataset.shown = Number(list.dataset.shown) + 20;
        apply();
      });
    });
    box.classList.add("filters-on");
    apply();
  });

  // --- Blocs repliés sur téléphone : <details data-fold-mobile open> -----------
  const phone = window.matchMedia("(max-width: 820px)").matches;
  document.querySelectorAll("details[data-fold-mobile]").forEach((d) => {
    if (phone) d.open = false;
    else d.querySelector("summary").addEventListener("click", (e) => e.preventDefault());
  });

  // --- Sommaire suivi (digest, revue, fiche) -----------------------------------
  const toc = document.querySelector(".toc[data-spy]");
  if (toc && "IntersectionObserver" in window) {
    const links = new Map([...toc.querySelectorAll("a[href^='#']")].map((a) => [a.hash.slice(1), a]));
    const seen = new Set();
    const mark = () => {
      const first = [...links.keys()].find((id) => seen.has(id));
      links.forEach((a, id) => a.classList.toggle("is-current", id === first));
    };
    const obs = new IntersectionObserver((entries) => {
      entries.forEach((e) => (e.isIntersecting ? seen.add(e.target.id) : seen.delete(e.target.id)));
      mark();
    }, { rootMargin: "-70px 0px -55% 0px" });
    links.forEach((_, id) => { const el = document.getElementById(id); if (el) obs.observe(el); });
  }
})();
