// Collects a structured description of every element a test could target.
// Used by the explorer (to build the locator catalogue) and by the healer (to find candidates).
// Evaluated with page.evaluate(SOURCE); returns an array of plain objects.
() => {
  const SELECTOR = [
    "button", "a[href]", "input", "select", "textarea", "table",
    "[role]", "[aria-label]", "[data-testid]",
  ].join(",");
  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();

  const roleOf = (el) => {
    const explicit = el.getAttribute("role");
    if (explicit) return explicit;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "").toLowerCase();
    if (tag === "button" || (tag === "input" && ["submit", "button", "reset"].includes(type))) return "button";
    if (tag === "a") return "link";
    if (tag === "select") return "combobox";
    if (tag === "textarea") return "textbox";
    if (tag === "input") {
      if (type === "checkbox") return "checkbox";
      if (type === "radio") return "radio";
      return "textbox";
    }
    if (tag === "table") return "table";
    return "";
  };

  const labelOf = (el) => {
    if (el.labels && el.labels.length) return clean(el.labels[0].innerText);
    const by = el.getAttribute("aria-labelledby");
    if (by) {
      const ref = document.getElementById(by);
      if (ref) return clean(ref.innerText);
    }
    return "";
  };

  const sectionOf = (el) => {
    const s = el.parentElement && el.parentElement.closest("section,[role=region],[role=dialog],form,main");
    if (!s) return "";
    const named = s.closest("section,[role=region],[role=dialog]") || s;
    if (named.getAttribute("aria-label")) return clean(named.getAttribute("aria-label"));
    const h = named.querySelector("h1,h2,h3");
    return h ? clean(h.innerText) : "";
  };

  const visible = (el) => !!(el.offsetParent || el.getClientRects().length);

  const items = [];
  document.querySelectorAll(SELECTOR).forEach((el) => {
    const tag = el.tagName.toLowerCase();
    if (tag === "input" && el.type === "hidden") return;
    if (el.closest("head,script,style,template")) return;
    const role = roleOf(el);
    if (!role && !el.getAttribute("aria-label") && !el.getAttribute("data-testid")) return;
    const isControl = ["button", "link"].includes(role);
    items.push({
      tag,
      role,
      type: (el.getAttribute("type") || "").toLowerCase(),
      id: el.id || "",
      testid: el.getAttribute("data-testid") || "",
      name: el.getAttribute("name") || "",
      text: isControl ? clean(el.innerText || el.value).slice(0, 80) : "",
      label: labelOf(el),
      aria_label: clean(el.getAttribute("aria-label")),
      placeholder: el.getAttribute("placeholder") || "",
      classes: Array.from(el.classList),
      section: sectionOf(el),
      visible: visible(el),
      _el: el,
    });
  });

  // Rank among elements with the same role in the same section (stable structural signal).
  const groups = {};
  for (const it of items) {
    const k = it.section + "|" + it.role;
    (groups[k] = groups[k] || []).push(it);
  }
  for (const list of Object.values(groups)) {
    list.forEach((it, i) => { it.rank = i; it.role_count = list.length; });
  }
  // Ranks are relative to all candidates of a role in a section; drop the DOM handle before returning.
  return items.map(({ _el, ...rest }) => rest);
}
