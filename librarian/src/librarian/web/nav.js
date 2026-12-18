"use strict";
// The one navigation every page shares (Home, New music, Duplicates, Sets,
// History, Runs) and the "Quit Librarian" button. A page puts
// <nav class="tabs" id="nav" data-active="home"></nav> in its header and loads this.
(function () {
  const ITEMS = [
    ["home", "/home.html", "#7da7ff", "Home"],
    ["new", "/newmusic.html", "#56d38f", "New music"],
    ["dupes", "/duplicates.html", "#e5ab5b", "Duplicates"],
    ["sets", "/setplan.html", "#b98ede", "Sets"],
    ["history", "/history.html", "#74b8d8", "History"],
    ["runs", "/runs.html", "#99a0ac", "Runs"],
  ];

  function style() {
    if (document.getElementById("nav-style")) return;
    const s = document.createElement("style");
    s.id = "nav-style";
    s.textContent = `
      .tab.soon{opacity:.45;cursor:default}
      .tab.soon:hover{color:inherit}
      .tab.soon small{font-size:10px;font-weight:600;opacity:.9}
      .quitbtn{font:600 12px/1.4 -apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif;background:transparent;
        color:#99a0ac;border:1px solid #2c313b;border-radius:7px;padding:5px 11px;cursor:pointer;box-shadow:none}
      .quitbtn:hover{color:#e9ebf1;background:#181b21;filter:none}
      .quit-done{max-width:520px;margin:18vh auto;text-align:center;color:#e9ebf1;
        font:15px/1.6 -apple-system,BlinkMacSystemFont,"SF Pro Text",sans-serif}`;
    document.head.appendChild(s);
  }

  function render() {
    const nav = document.getElementById("nav");
    if (!nav) return;
    style();
    const active = nav.dataset.active || "";
    nav.className = "tabs";
    nav.innerHTML = "";
    for (const [key, href, color, label] of ITEMS) {
      const el = document.createElement(href ? "a" : "span");
      el.className = "tab" + (key === active ? " active" : "") + (href ? "" : " soon");
      if (href) el.href = href;
      else el.title = "Coming next";
      const dot = document.createElement("span");
      dot.className = "dot";
      dot.style.background = color;
      el.appendChild(dot);
      el.appendChild(document.createTextNode(label));
      if (!href) {
        const s = document.createElement("small");
        s.textContent = "coming next";
        el.appendChild(s);
      }
      nav.appendChild(el);
    }
    const header = nav.closest("header");
    if (header && !header.querySelector(".quitbtn")) {
      const b = document.createElement("button");
      b.className = "quitbtn";
      b.type = "button";
      b.textContent = "Quit Librarian";
      b.onclick = quit;
      header.appendChild(b);
    }
  }

  async function quit() {
    if (!confirm("Quit Librarian? Nothing is lost; open it again from the Dock.")) return;
    try {
      const r = await fetch("/api/quit", { method: "POST" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { alert(j.detail || "Librarian could not quit just now."); return; }
      document.body.innerHTML = "";
      const d = document.createElement("div");
      d.className = "quit-done";
      d.textContent = j.message || "Librarian has stopped. You can close this tab.";
      document.body.appendChild(d);
    } catch (e) {
      alert("Librarian could not be reached. It may already have stopped.");
    }
  }

  window.LibNav = { render };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", render);
  else render();
})();
