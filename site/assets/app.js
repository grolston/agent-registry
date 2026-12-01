(function () {
  "use strict";

  function store(key, value) {
    try {
      if (value === undefined) return localStorage.getItem(key) || "";
      localStorage.setItem(key, value);
    } catch (e) {
      return "";
    }
  }

  // Theme toggle ------------------------------------------------------------
  var toggle = document.querySelector("[data-theme-toggle]");
  if (toggle) {
    toggle.addEventListener("click", function () {
      var root = document.documentElement;
      var dark = root.dataset.theme
        ? root.dataset.theme === "dark"
        : window.matchMedia("(prefers-color-scheme: dark)").matches;
      root.dataset.theme = dark ? "light" : "dark";
      store("theme", root.dataset.theme);
    });
  }

  // Copy buttons ------------------------------------------------------------
  function copy(text, button) {
    var label = button.querySelector("span");
    var original = label ? label.textContent : "";
    function done(ok) {
      if (!label) return;
      label.textContent = ok ? "Copied" : "Copy failed";
      button.classList.toggle("is-done", ok);
      setTimeout(function () {
        label.textContent = original;
        button.classList.remove("is-done");
      }, 1600);
    }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, function () { done(false); });
      return;
    }
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    done(ok);
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy], [data-copy-text]");
    if (!button) return;
    if (button.hasAttribute("data-copy-text")) {
      copy(button.getAttribute("data-copy-text"), button);
    } else {
      var code = button.closest(".code").querySelector("code");
      copy(code.textContent, button);
    }
  });

  // Organization / repository fields ----------------------------------------
  var fields = document.querySelectorAll("[data-field]");
  var valid = /^[A-Za-z0-9._-]*$/;

  function personalize() {
    var org = store("org");
    var repo = store("repo");
    // One stack per repository: the stack name gets the repository appended.
    function stackName(base) {
      return repo ? (base + "-" + repo.replace(/[^A-Za-z0-9-]/g, "-")).slice(0, 128) : base;
    }
    document.querySelectorAll("code[data-template]").forEach(function (code) {
      code.textContent = code.dataset.template
        .split("{{ORG}}").join(org || "<your-org>")
        .split("{{REPO}}").join(repo || "<your-repo>")
        .split("{{STACK}}").join(stackName(code.dataset.stack || ""));
    });
    document.querySelectorAll("a[data-launch]").forEach(function (link) {
      var base = link.dataset.stack;
      var url = link.dataset.launch.replace("stackName=" + base, "stackName=" + stackName(base));
      if (org) url += "&param_GitHubOrganization=" + encodeURIComponent(org);
      if (repo) url += "&param_RepositoryName=" + encodeURIComponent(repo);
      link.href = url;
    });
  }

  fields.forEach(function (input) {
    input.value = store(input.dataset.field);
    input.addEventListener("input", function () {
      var value = input.value.trim();
      var ok = valid.test(value);
      input.setAttribute("aria-invalid", ok ? "false" : "true");
      if (ok) {
        store(input.dataset.field, value);
        personalize();
      }
    });
  });
  if (fields.length) personalize();

  // Registry table: search and filter ---------------------------------------
  var query = document.getElementById("q");
  var rows = document.querySelectorAll("table.agents tbody tr");
  if (query && rows.length) {
    var chips = document.querySelectorAll(".chip[data-filter]");
    var empty = document.getElementById("empty");
    var filter = "all";

    function apply() {
      var terms = query.value.toLowerCase().split(/\s+/).filter(Boolean);
      var shown = 0;
      rows.forEach(function (row) {
        var match = (filter === "all" || row.dataset.access === filter) &&
          terms.every(function (t) { return row.dataset.search.indexOf(t) !== -1; });
        row.hidden = !match;
        if (match) shown += 1;
      });
      empty.hidden = shown !== 0;
    }

    query.addEventListener("input", apply);
    chips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        filter = chip.dataset.filter;
        chips.forEach(function (c) { c.setAttribute("aria-pressed", c === chip ? "true" : "false"); });
        apply();
      });
    });
    document.getElementById("reset").addEventListener("click", function () {
      query.value = "";
      chips[0].click();
      query.focus();
    });

    // The whole row opens the agent, not only its name.
    rows.forEach(function (row) {
      row.addEventListener("click", function (event) {
        if (event.target.closest("a") || window.getSelection().toString()) return;
        var link = row.querySelector("a.row-link");
        if (event.metaKey || event.ctrlKey) window.open(link.href, "_blank");
        else window.location.href = link.href;
      });
    });
  }
})();
