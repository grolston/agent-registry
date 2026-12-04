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

  // Repository fields -------------------------------------------------------
  // The same values feed the deploy link, the command snippets, and the
  // CloudShell command builder. They are kept in this browser only.
  var fields = document.querySelectorAll("[data-field]");
  var rules = {
    org: /^[A-Za-z0-9-]*$/,
    repo: /^([A-Za-z0-9._-]*|\*)$/,
    orgid: /^(\d*|\*)$/,
    repoid: /^(\d*|\*)$/
  };

  function id(name) {
    var value = store(name);
    return /^\d+$/.test(value) ? value : "";
  }

  // One stack per repository: the stack name gets the repository appended.
  function stackName(base) {
    var repo = store("repo");
    if (!repo) return base;
    var suffix = repo === "*" ? "all-repos" : repo.replace(/[^A-Za-z0-9-]/g, "-");
    return (base + "-" + suffix).slice(0, 128);
  }

  function personalize() {
    var org = store("org");
    var repo = store("repo");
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
      if (id("orgid")) url += "&param_GitHubOrganizationId=" + id("orgid");
      if (repo) url += "&param_RepositoryName=" + encodeURIComponent(repo);
      if (id("repoid")) url += "&param_RepositoryId=" + id("repoid");
      link.href = url;
    });
  }

  fields.forEach(function (input) {
    var name = input.dataset.field;
    input.value = store(name);
    input.addEventListener("input", function () {
      var value = input.value.trim();
      var ok = rules[name].test(value);
      input.setAttribute("aria-invalid", ok ? "false" : "true");
      if (!ok) return;
      store(name, value);
      fields.forEach(function (other) {
        if (other !== input && other.dataset.field === name) {
          other.value = value;
          other.setAttribute("aria-invalid", "false");
        }
      });
      personalize();
    });
  });
  if (fields.length) personalize();

  // CloudShell command builder ------------------------------------------------
  document.querySelectorAll("[data-builder]").forEach(function (builder) {
    var output = builder.querySelector("[data-builder-output]");
    var error = builder.querySelector("[data-builder-error]");
    var roleLine = builder.querySelector("[data-builder-role]");

    function field(name) {
      return builder.querySelector('[data-field="' + name + '"]').value.trim();
    }
    function fail(message) {
      error.textContent = message;
      error.hidden = false;
      output.hidden = true;
    }
    // Values are checked against strict patterns above, so the only shell
    // character that can appear is *, which is quoted.
    function param(key, value) {
      var pair = "ParameterKey=" + key + ",ParameterValue=" + value;
      return value.indexOf("*") === -1 ? pair : "'" + pair + "'";
    }

    builder.addEventListener("input", function () {
      output.hidden = true;
      error.hidden = true;
    });

    builder.querySelector("[data-generate]").addEventListener("click", function () {
      var org = field("org"), repo = field("repo");
      var orgId = field("orgid"), repoId = field("repoid");
      if (!org) return fail("Enter the GitHub organization name.");
      if (!rules.org.test(org)) return fail("The organization name can contain only letters, digits, and hyphens.");
      if (!repo) return fail("Enter the repository name, or * for every repository in the organization.");
      if (!rules.repo.test(repo)) return fail("The repository name can contain only letters, digits, dots, underscores, and hyphens, or be * on its own.");
      if (!rules.orgid.test(orgId)) return fail("The organization ID is a number. Leave it empty if you do not have it.");
      if (!rules.repoid.test(repoId)) return fail("The repository ID is a number. Leave it empty if you do not have it.");
      orgId = orgId === "*" ? "" : orgId;
      repoId = repoId === "*" ? "" : repoId;

      var params = [param("GitHubOrganization", org), param("RepositoryName", repo)];
      if (orgId) params.push(param("GitHubOrganizationId", orgId));
      if (repoId) params.push(param("RepositoryId", repoId));
      var extras = builder.querySelectorAll("[data-param]");
      for (var i = 0; i < extras.length; i += 1) {
        var value = extras[i].value.trim();
        if (!/^[A-Za-z0-9*._-]*$/.test(value)) {
          return fail(extras[i].dataset.param + " can contain only letters, digits, dots, underscores, hyphens, and *.");
        }
        if (value && value !== "*") params.push(param(extras[i].dataset.param, value));
      }

      var role = "gh-actions-" + org + (orgId ? "-" + orgId : "") + "-" +
        repo.split("*").join("-") + (repoId ? "-" + repoId : "") + "-" + builder.dataset.agent;
      if (role.length > 64) {
        return fail("The role name would be " + role.length + " characters (" + role +
          "). IAM allows 64, so this stack would fail. Leave out the IDs, or deploy for a shorter repository name.");
      }

      var target = "--region " + builder.dataset.region + " --stack-name " + stackName(builder.dataset.stack);
      var command = "aws cloudformation create-stack " + target +
        " --template-url " + builder.dataset.templateUrl +
        " --capabilities CAPABILITY_NAMED_IAM --parameters " + params.join(" ") +
        " && aws cloudformation wait stack-create-complete " + target +
        " && aws cloudformation describe-stacks " + target +
        " --query \"Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue\" --output text";

      output.querySelector("code").textContent = command;
      roleLine.textContent = "Creates the role " + role + " and prints its ARN when the stack is ready.";
      error.hidden = true;
      output.hidden = false;
    });
  });

  // Collapsible setup steps ---------------------------------------------------
  var steps = document.querySelectorAll("details.step:not(.overview)");
  var stepsToggle = document.querySelector("[data-steps-toggle]");
  if (stepsToggle) {
    stepsToggle.addEventListener("click", function () {
      var open = stepsToggle.textContent === "Expand all";
      steps.forEach(function (step) { step.open = open; });
      stepsToggle.textContent = open ? "Collapse all" : "Expand all";
    });
  }
  // A link to a closed step, or to something inside one, opens it first.
  function openTarget() {
    if (location.hash.length < 2) return;
    var target = document.getElementById(decodeURIComponent(location.hash.slice(1)));
    if (!target) return;
    for (var node = target; node; node = node.parentElement) {
      if (node.tagName === "DETAILS") node.open = true;
    }
    target.scrollIntoView();
  }
  window.addEventListener("hashchange", openTarget);
  openTarget();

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
