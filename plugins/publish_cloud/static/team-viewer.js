(function () {
  "use strict";

  var scriptEl =
    document.currentScript || document.querySelector("script[data-snapshot-id]");
  if (!scriptEl) return;
  var snapshotId = (scriptEl.getAttribute("data-snapshot-id") || "").trim();
  if (!snapshotId) return;

  var root = document.getElementById("se-atlas-root");
  if (!root) return;

  var sessionKey = "se_publish_session_" + snapshotId;
  var sessionId = "";
  try {
    sessionId = sessionStorage.getItem(sessionKey) || "";
  } catch (_e) {
    sessionId = "";
  }
  if (!sessionId) {
    sessionId =
      "v-" + Math.random().toString(36).slice(2, 10) + "-" + Date.now().toString(36);
    try {
      sessionStorage.setItem(sessionKey, sessionId);
    } catch (_e) {
      // ignore storage restrictions
    }
  }

  var OVERVIEW_MAX_NODES = 60;
  var SVG_NS = "http://www.w3.org/2000/svg";
  var STATUS_ORDER = ["draft", "reviewed", "tested", "confirmed", "blocked"];
  var STATUS_COLORS = {
    confirmed: "#10b981",
    tested: "#0d9488",
    reviewed: "#2563eb",
    draft: "#f59e0b",
    blocked: "#ef4444",
  };
  var CHART_COLORS = [
    "#2563eb",
    "#10b981",
    "#f59e0b",
    "#ef4444",
    "#0d9488",
    "#7c3aed",
    "#0284c7",
    "#ea580c",
  ];

  var DIAGRAM_TYPES = [
    { value: "graph", label: "Graph" },
    { value: "flowchart", label: "Flowchart" },
    { value: "sequence", label: "Sequence" },
    { value: "class", label: "Class" },
    { value: "er", label: "ER" },
    { value: "state", label: "State" },
    { value: "gantt", label: "Gantt" },
    { value: "pie", label: "Pie" },
    { value: "mindmap", label: "Mind Map" },
    { value: "timeline", label: "Timeline" },
    { value: "sankey", label: "Sankey" },
  ];
  var VALID_DIAGRAM_TYPES = Object.create(null);
  DIAGRAM_TYPES.forEach(function (dt) {
    VALID_DIAGRAM_TYPES[dt.value] = true;
  });

  var state = {
    meta: null,
    aspects: [],
    aspectOrder: [],
    aspectTitles: Object.create(null),
    nodes: [],
    nodeById: Object.create(null),
    edges: [],
    inEdges: Object.create(null),
    outEdges: Object.create(null),
    childrenByParent: Object.create(null),
    descCount: Object.create(null),
    incidentCount: Object.create(null),
    layout: Object.create(null),
    nodeSizes: Object.create(null),
    scopeNodes: [],
    scopeEdges: [],
    collapsedTree: Object.create(null),
    diagramType: "graph",
    aspectFilter: "all",
    drillPath: [],
    statusFilter: "all",
    search: "",
    selectedId: null,
    sidebarCollapsed: false,
    panX: 40,
    panY: 64,
    zoom: 0.9,
    connected: false,
    readonlyReason: "",
    participants: Object.create(null),
    followingId: null,
    remoteFocus: Object.create(null),
    remoteViewports: Object.create(null),
    remoteCursors: Object.create(null),
  };

  function safeColor(color) {
    var c = String(color || "").trim();
    return /^#[0-9a-fA-F]{3,8}$/.test(c) ? c : "#2563EB";
  }

  function statusColor(status) {
    return STATUS_COLORS[status] || "#64748b";
  }

  function initials(name) {
    var parts = String(name || "?")
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    if (parts.length === 0) return "?";
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function svgEl(tag, attrs, text) {
    var el = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) {
        el.setAttribute(k, String(attrs[k]));
      });
    }
    if (text !== undefined) el.textContent = text;
    return el;
  }

  function arraysEqual(a, b) {
    if (a === b) return true;
    if (!Array.isArray(a) || !Array.isArray(b)) return false;
    if (a.length !== b.length) return false;
    for (var i = 0; i < a.length; i++) {
      if (a[i] !== b[i]) return false;
    }
    return true;
  }

  function orderAspectNames(names) {
    function rank(a) {
      if (a === "sources") return -1;
      if (a === "implementation") return 1e9;
      var idx = state.aspectOrder.indexOf(a);
      return idx >= 0 ? idx : 1e8;
    }
    return names.slice().sort(function (a, b) {
      var ra = rank(a);
      var rb = rank(b);
      if (ra !== rb) return ra - rb;
      return a.localeCompare(b);
    });
  }

  function dominantStatus(tally) {
    var best = "reviewed";
    var bestCount = -1;
    Object.keys(tally).forEach(function (st) {
      var cnt = tally[st];
      if (
        cnt > bestCount ||
        (cnt === bestCount &&
          STATUS_ORDER.indexOf(st) > STATUS_ORDER.indexOf(best))
      ) {
        best = st;
        bestCount = cnt;
      }
    });
    return best;
  }

  // Build Shell UI
  root.innerHTML = "";
  var app = document.createElement("div");
  app.className = "se-app";

  // Top Bar
  var topbar = document.createElement("div");
  topbar.className = "se-topbar";

  var sidebarToggle = document.createElement("button");
  sidebarToggle.type = "button";
  sidebarToggle.className = "se-icon-btn";
  sidebarToggle.title = "Toggle Model Tree";
  sidebarToggle.setAttribute("aria-expanded", "true");
  sidebarToggle.textContent = "☰";
  topbar.appendChild(sidebarToggle);

  var brand = document.createElement("div");
  brand.className = "se-brand";
  var brandTitle = document.createElement("div");
  brandTitle.className = "se-brand-title";
  brandTitle.textContent = "Spec Editor Atlas";
  var brandMeta = document.createElement("div");
  brandMeta.className = "se-brand-meta";
  brandMeta.textContent = "Loading…";
  brand.appendChild(brandTitle);
  brand.appendChild(brandMeta);
  topbar.appendChild(brand);

  var searchInput = document.createElement("input");
  searchInput.type = "search";
  searchInput.className = "se-search";
  searchInput.placeholder = "Search elements ( / )";
  topbar.appendChild(searchInput);

  var aspectSelect = document.createElement("select");
  aspectSelect.className = "se-select";
  aspectSelect.setAttribute("aria-label", "Filter by aspect");
  topbar.appendChild(aspectSelect);

  var statusSelect = document.createElement("select");
  statusSelect.className = "se-select";
  statusSelect.setAttribute("aria-label", "Filter by status");
  ["all", "confirmed", "tested", "reviewed", "draft", "blocked"].forEach(
    function (st) {
      var opt = document.createElement("option");
      opt.value = st;
      opt.textContent = st === "all" ? "All statuses" : st;
      statusSelect.appendChild(opt);
    }
  );
  topbar.appendChild(statusSelect);

  var diagramSelect = document.createElement("select");
  diagramSelect.className = "se-select";
  diagramSelect.setAttribute("aria-label", "Diagram type");
  DIAGRAM_TYPES.forEach(function (dt) {
    var opt = document.createElement("option");
    opt.value = dt.value;
    opt.textContent = dt.label;
    diagramSelect.appendChild(opt);
  });
  topbar.appendChild(diagramSelect);

  var zoomGroup = document.createElement("div");
  zoomGroup.className = "se-zoom-group";
  var zoomOutBtn = document.createElement("button");
  zoomOutBtn.type = "button";
  zoomOutBtn.className = "se-icon-btn";
  zoomOutBtn.textContent = "−";
  var zoomPct = document.createElement("span");
  zoomPct.className = "se-zoom-pct";
  zoomPct.textContent = "90%";
  var zoomInBtn = document.createElement("button");
  zoomInBtn.type = "button";
  zoomInBtn.className = "se-icon-btn";
  zoomInBtn.textContent = "+";
  var zoomFitBtn = document.createElement("button");
  zoomFitBtn.type = "button";
  zoomFitBtn.className = "se-icon-btn";
  zoomFitBtn.textContent = "Fit";
  zoomGroup.appendChild(zoomOutBtn);
  zoomGroup.appendChild(zoomPct);
  zoomGroup.appendChild(zoomInBtn);
  zoomGroup.appendChild(zoomFitBtn);
  topbar.appendChild(zoomGroup);

  var spacer = document.createElement("div");
  spacer.className = "se-spacer";
  topbar.appendChild(spacer);

  // Team Presence Bar
  var bar = document.createElement("div");
  bar.className = "se-team-bar";
  bar.setAttribute("data-testid", "team-presence-bar");
  var dot = document.createElement("span");
  dot.className = "se-status-dot";
  var statusLabel = document.createElement("span");
  statusLabel.className = "se-status-label";
  statusLabel.textContent = "Connecting…";
  var viewerList = document.createElement("div");
  viewerList.className = "se-viewer-list";
  bar.appendChild(dot);
  bar.appendChild(statusLabel);
  bar.appendChild(viewerList);
  topbar.appendChild(bar);

  app.appendChild(topbar);

  // Workspace
  var workspace = document.createElement("div");
  workspace.className = "se-workspace";

  // Left Sidebar
  var sidebar = document.createElement("aside");
  sidebar.className = "se-sidebar";
  var sidebarHeader = document.createElement("div");
  sidebarHeader.className = "se-sidebar-header";
  var sidebarTitle = document.createElement("span");
  sidebarTitle.className = "se-sidebar-title";
  sidebarTitle.textContent = "Model Tree";
  var sidebarCollapseBtn = document.createElement("button");
  sidebarCollapseBtn.type = "button";
  sidebarCollapseBtn.className = "se-sidebar-collapse-btn";
  sidebarCollapseBtn.title = "Minimize Model Tree";
  sidebarCollapseBtn.setAttribute("aria-label", "Minimize Model Tree");
  sidebarCollapseBtn.textContent = "«";
  sidebarCollapseBtn.addEventListener("click", function () {
    setSidebarCollapsed(true);
  });
  sidebarHeader.appendChild(sidebarTitle);
  sidebarHeader.appendChild(sidebarCollapseBtn);
  var treeEl = document.createElement("div");
  treeEl.className = "se-tree";
  sidebar.appendChild(sidebarHeader);
  sidebar.appendChild(treeEl);
  workspace.appendChild(sidebar);

  // Center Canvas
  var viewport = document.createElement("div");
  viewport.className = "se-viewport";
  var world = document.createElement("div");
  world.className = "se-world";
  var edgesSvg = document.createElementNS(SVG_NS, "svg");
  edgesSvg.setAttribute("class", "se-edges");
  var decorLayer = document.createElement("div");
  decorLayer.className = "se-decor-layer";
  var nodesLayer = document.createElement("div");
  var cursorLayer = document.createElement("div");
  cursorLayer.className = "se-cursor-layer";
  world.appendChild(decorLayer);
  world.appendChild(edgesSvg);
  world.appendChild(nodesLayer);
  world.appendChild(cursorLayer);
  viewport.appendChild(world);

  // Top-left Canvas Controls (Restore sidebar + Breadcrumbs)
  var canvasControls = document.createElement("div");
  canvasControls.className = "se-canvas-controls";
  canvasControls.addEventListener("pointerdown", function (ev) {
    ev.stopPropagation();
  });

  var sidebarExpandBtn = document.createElement("button");
  sidebarExpandBtn.type = "button";
  sidebarExpandBtn.className = "se-sidebar-expand-btn";
  sidebarExpandBtn.title = "Show Model Tree";
  sidebarExpandBtn.setAttribute("aria-label", "Show Model Tree");
  sidebarExpandBtn.textContent = "» Model Tree";
  sidebarExpandBtn.hidden = true;
  sidebarExpandBtn.addEventListener("click", function (ev) {
    ev.stopPropagation();
    setSidebarCollapsed(false);
  });
  canvasControls.appendChild(sidebarExpandBtn);

  var breadcrumbsNav = document.createElement("nav");
  breadcrumbsNav.className = "se-breadcrumbs";
  breadcrumbsNav.setAttribute("aria-label", "Diagram scope");
  canvasControls.appendChild(breadcrumbsNav);
  viewport.appendChild(canvasControls);

  // Floating Following Banner
  var followBanner = document.createElement("div");
  followBanner.className = "se-follow-banner";
  followBanner.hidden = true;
  var followBannerDot = document.createElement("span");
  followBannerDot.className = "se-follow-banner-dot";
  var followBannerText = document.createElement("span");
  var followBannerStop = document.createElement("button");
  followBannerStop.type = "button";
  followBannerStop.className = "se-follow-banner-stop";
  followBannerStop.textContent = "Stop";
  followBannerStop.addEventListener("click", function (ev) {
    ev.stopPropagation();
    detachFollow();
  });
  followBanner.appendChild(followBannerDot);
  followBanner.appendChild(followBannerText);
  followBanner.appendChild(followBannerStop);
  viewport.appendChild(followBanner);

  workspace.appendChild(viewport);

  // Right Inspector
  var inspector = document.createElement("aside");
  inspector.className = "se-inspector";
  workspace.appendChild(inspector);

  app.appendChild(workspace);
  root.appendChild(app);

  var cursorNodes = Object.create(null);
  var nodeDomById = Object.create(null);
  var socket = null;
  var lastViewportSent = 0;
  var viewportTimer = null;
  var lastCursorSent = 0;
  var worldBounds = { minX: 0, minY: 0, maxX: 1200, maxY: 720, width: 1200, height: 720 };

  function setSidebarCollapsed(collapsed) {
    state.sidebarCollapsed = Boolean(collapsed);
    workspace.classList.toggle("se-sidebar-collapsed", state.sidebarCollapsed);
    sidebarToggle.setAttribute("aria-expanded", String(!state.sidebarCollapsed));
    sidebarExpandBtn.hidden = !state.sidebarCollapsed;
  }

  function getCurrentViewportPayload() {
    var rect = viewport.getBoundingClientRect();
    var centerX = rect.width ? (rect.width / 2 - state.panX) / state.zoom : 0;
    var centerY = rect.height ? (rect.height / 2 - state.panY) / state.zoom : 0;
    return {
      panX: state.panX,
      panY: state.panY,
      zoom: state.zoom,
      centerX: centerX,
      centerY: centerY,
      diagramType: state.diagramType,
      aspectFilter: state.aspectFilter,
      drillPath: state.drillPath.slice(),
    };
  }

  function sendViewportNow() {
    lastViewportSent = Date.now();
    if (viewportTimer) {
      clearTimeout(viewportTimer);
      viewportTimer = null;
    }
    sendEvent("viewport", getCurrentViewportPayload());
  }

  function scheduleViewportBroadcast() {
    var now = Date.now();
    var elapsed = now - lastViewportSent;
    if (elapsed >= 80) {
      sendViewportNow();
    } else if (!viewportTimer) {
      viewportTimer = setTimeout(function () {
        viewportTimer = null;
        sendViewportNow();
      }, 80 - elapsed);
    }
  }

  function applyTransform(broadcast) {
    world.style.transform =
      "translate(" +
      Math.round(state.panX) +
      "px, " +
      Math.round(state.panY) +
      "px) scale(" +
      state.zoom.toFixed(3) +
      ")";
    viewport.style.backgroundSize =
      Math.max(12, Math.round(22 * state.zoom)) +
      "px " +
      Math.max(12, Math.round(22 * state.zoom)) +
      "px";
    viewport.style.backgroundPosition =
      Math.round(state.panX) + "px " + Math.round(state.panY) + "px";
    zoomPct.textContent = Math.round(state.zoom * 100) + "%";

    if (broadcast) {
      scheduleViewportBroadcast();
    }
  }

  function applyRemoteViewport(vp) {
    if (!vp || typeof vp !== "object") return;
    var needsRender = false;
    if (
      typeof vp.diagramType === "string" &&
      VALID_DIAGRAM_TYPES[vp.diagramType] &&
      vp.diagramType !== state.diagramType
    ) {
      state.diagramType = vp.diagramType;
      diagramSelect.value = vp.diagramType;
      needsRender = true;
    }
    if (typeof vp.aspectFilter === "string" && vp.aspectFilter !== state.aspectFilter) {
      state.aspectFilter = vp.aspectFilter;
      aspectSelect.value = vp.aspectFilter;
      needsRender = true;
    }
    if (Array.isArray(vp.drillPath) && !arraysEqual(vp.drillPath, state.drillPath)) {
      state.drillPath = vp.drillPath.filter(function (x) {
        return typeof x === "string" && x.length > 0;
      });
      needsRender = true;
    }
    if (needsRender) {
      renderCanvas();
    }
    if (typeof vp.zoom === "number" && isFinite(vp.zoom)) {
      state.zoom = Math.max(0.2, Math.min(2.2, vp.zoom));
    }
    var rect = viewport.getBoundingClientRect();
    if (
      typeof vp.centerX === "number" &&
      typeof vp.centerY === "number" &&
      isFinite(vp.centerX) &&
      isFinite(vp.centerY) &&
      rect.width &&
      rect.height
    ) {
      state.panX = rect.width / 2 - vp.centerX * state.zoom;
      state.panY = rect.height / 2 - vp.centerY * state.zoom;
    } else {
      if (typeof vp.panX === "number" && isFinite(vp.panX)) state.panX = vp.panX;
      if (typeof vp.panY === "number" && isFinite(vp.panY)) state.panY = vp.panY;
    }
    applyTransform(false);
  }

  function jumpToParticipant(id) {
    var vp = state.remoteViewports[id];
    var cur = state.remoteCursors[id];
    var foc = state.remoteFocus[id];
    if (vp) {
      applyRemoteViewport(vp);
    } else if (cur && typeof cur.x === "number" && typeof cur.y === "number") {
      var rect = viewport.getBoundingClientRect();
      if (rect.width && rect.height) {
        state.panX = rect.width / 2 - cur.x * state.zoom;
        state.panY = rect.height / 2 - cur.y * state.zoom;
        applyTransform(false);
      }
    } else if (foc && foc.element_id) {
      pendingInspectorScroll = {
        element_id: foc.element_id,
        scrollTop: foc.scrollTop,
        scrollRatio: foc.scrollRatio,
      };
      focusNode(foc.element_id, false);
      return;
    }

    if (foc && foc.element_id) {
      if (state.selectedId === foc.element_id) {
        applyInspectorScroll(foc.scrollTop, foc.scrollRatio);
      } else {
        pendingInspectorScroll = {
          element_id: foc.element_id,
          scrollTop: foc.scrollTop,
          scrollRatio: foc.scrollRatio,
        };
        state.selectedId = foc.element_id;
        updateSelectionHighlight();
        openInspector(foc.element_id);
      }
    } else if (state.selectedId) {
      closeInspector(false);
    }
  }

  function renderFollowBanner() {
    if (!state.followingId || !state.participants[state.followingId]) {
      followBanner.hidden = true;
      return;
    }
    var p = state.participants[state.followingId];
    var color = safeColor(p.color);
    followBannerDot.style.backgroundColor = color;
    followBanner.style.borderColor = color;
    followBannerText.textContent = "Following " + (p.display_name || "Guest");
    followBanner.hidden = false;
  }

  function detachFollow() {
    if (state.followingId) {
      state.followingId = null;
      renderBar();
    }
  }

  function fitToView() {
    var rect = viewport.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    var w = Math.max(320, worldBounds.width);
    var h = Math.max(240, worldBounds.height);
    var scaleX = (rect.width - 96) / w;
    var scaleY = (rect.height - 120) / h;
    state.zoom = Math.max(0.2, Math.min(1.25, Math.min(scaleX, scaleY)));
    var midX = worldBounds.minX + worldBounds.width / 2;
    var midY = worldBounds.minY + worldBounds.height / 2;
    state.panX = rect.width / 2 - midX * state.zoom;
    state.panY = rect.height / 2 + 12 - midY * state.zoom;
    applyTransform(true);
  }

  function focusNode(id, broadcast) {
    var node = state.nodeById[id];
    if (!node) return;
    state.selectedId = id;
    var pos = state.layout[id];
    var sz = state.nodeSizes[id];
    if (pos && sz) {
      var rect = viewport.getBoundingClientRect();
      state.zoom = Math.max(state.zoom, 0.9);
      state.panX = rect.width / 2 - (pos.x + sz.w / 2) * state.zoom;
      state.panY = rect.height / 2 - (pos.y + sz.h / 2) * state.zoom;
      applyTransform(broadcast);
    }
    updateSelectionHighlight();
    openInspector(id);
    if (broadcast) {
      sendEvent("focus", getCurrentFocusPayload());
    }
  }

  function drillIntoAspect(aspect) {
    detachFollow();
    state.aspectFilter = aspect;
    state.drillPath = [];
    aspectSelect.value = aspect;
    renderCanvas();
    fitToView();
  }

  function drillIntoElement(elementId) {
    var n = state.nodeById[elementId];
    if (!n) return;
    var kids = state.childrenByParent[elementId];
    if (!kids || !kids.length) return;
    detachFollow();
    if (state.aspectFilter !== n.aspect) {
      state.aspectFilter = n.aspect;
      aspectSelect.value = n.aspect;
      state.drillPath = [elementId];
    } else if (state.drillPath[state.drillPath.length - 1] !== elementId) {
      state.drillPath.push(elementId);
    }
    renderCanvas();
    fitToView();
  }

  function setWorldBounds(minX, minY, maxX, maxY, pad) {
    var p = pad === undefined ? 120 : pad;
    var loX = isFinite(minX) ? minX : 0;
    var loY = isFinite(minY) ? minY : 0;
    var hiX = isFinite(maxX) ? maxX : 800;
    var hiY = isFinite(maxY) ? maxY : 500;
    worldBounds = {
      minX: loX,
      minY: loY,
      maxX: hiX,
      maxY: hiY,
      width: Math.max(200, hiX - loX),
      height: Math.max(160, hiY - loY),
    };
    var sx = loX - p;
    var sy = loY - p;
    var sw = worldBounds.width + p * 2;
    var sh = worldBounds.height + p * 2;
    edgesSvg.style.left = sx + "px";
    edgesSvg.style.top = sy + "px";
    edgesSvg.setAttribute("width", String(sw));
    edgesSvg.setAttribute("height", String(sh));
    edgesSvg.setAttribute("viewBox", sx + " " + sy + " " + sw + " " + sh);
  }

  function resetEdgesSvgDefs() {
    edgesSvg.innerHTML = "";
    var defs = svgEl("defs");
    var m1 = svgEl("marker", {
      id: "se-arrow",
      viewBox: "0 0 10 10",
      refX: "8.5",
      refY: "5",
      markerWidth: "6",
      markerHeight: "6",
      orient: "auto-start-reverse",
    });
    m1.appendChild(svgEl("path", { d: "M 0 1.2 L 9 5 L 0 8.8 z", class: "se-arrow-head" }));
    var m2 = svgEl("marker", {
      id: "se-arrow-active",
      viewBox: "0 0 10 10",
      refX: "8.5",
      refY: "5",
      markerWidth: "7",
      markerHeight: "7",
      orient: "auto-start-reverse",
    });
    m2.appendChild(
      svgEl("path", { d: "M 0 1.2 L 9 5 L 0 8.8 z", class: "se-arrow-head-active" })
    );
    var m3 = svgEl("marker", {
      id: "se-uml-arrow",
      viewBox: "0 0 12 12",
      refX: "10",
      refY: "6",
      markerWidth: "8",
      markerHeight: "8",
      orient: "auto-start-reverse",
    });
    m3.appendChild(svgEl("path", { d: "M 1.5 1.8 L 10 6 L 1.5 10.2", class: "se-uml-arrow-vee" }));
    defs.appendChild(m1);
    defs.appendChild(m2);
    defs.appendChild(m3);
    edgesSvg.appendChild(defs);
  }

  function updateSelectionHighlight() {
    Object.keys(nodeDomById).forEach(function (id) {
      var el = nodeDomById[id];
      el.classList.toggle("se-selected", id === state.selectedId);
      var oldBadge = el.querySelector(".se-remote-focus-badge");
      if (oldBadge) oldBadge.remove();
    });
    Object.keys(state.remoteFocus).forEach(function (sid) {
      if (sid === sessionId) return;
      var info = state.remoteFocus[sid];
      if (!info || !info.element_id) return;
      var el = nodeDomById[info.element_id];
      if (!el) return;
      var badge = document.createElement("span");
      badge.className = "se-remote-focus-badge";
      badge.style.backgroundColor = safeColor(info.color);
      badge.textContent = info.display_name || "Guest";
      el.appendChild(badge);
    });
    Array.prototype.forEach.call(
      treeEl.querySelectorAll(".se-tree-item"),
      function (btn) {
        btn.classList.toggle(
          "se-selected",
          btn.getAttribute("data-id") === state.selectedId
        );
      }
    );
    if (
      state.diagramType === "graph" ||
      state.diagramType === "flowchart" ||
      state.diagramType === "class" ||
      state.diagramType === "er" ||
      state.diagramType === "mindmap"
    ) {
      renderScopeEdges(state.diagramType);
    }
  }

  function getFilteredNodes() {
    var q = state.search.trim().toLowerCase();
    return state.nodes.filter(function (n) {
      if (state.statusFilter !== "all" && n.status !== state.statusFilter) return false;
      if (q) {
        if (state.aspectFilter !== "all" && n.aspect !== state.aspectFilter) return false;
        return (
          n.id.toLowerCase().indexOf(q) !== -1 ||
          n.title.toLowerCase().indexOf(q) !== -1 ||
          n.aspect.toLowerCase().indexOf(q) !== -1
        );
      }
      return true;
    });
  }

  function bundleEdges(edges, rollupFn, shownSet) {
    var bundled = Object.create(null);
    edges.forEach(function (e) {
      if (e.type === "parent") return;
      var s = rollupFn(e.source);
      var t = rollupFn(e.target);
      if (!s || !t || s === t || !shownSet[s] || !shownSet[t]) return;
      var key = s + "\u0000" + t + "\u0000" + e.type;
      if (!bundled[key]) {
        bundled[key] = { source: s, target: t, relType: e.type, count: 1 };
      } else {
        bundled[key].count += 1;
      }
    });
    return Object.keys(bundled)
      .map(function (k) {
        return bundled[k];
      })
      .sort(function (a, b) {
        return b.count - a.count;
      });
  }

  function buildScopeGraph(filtered) {
    var q = state.search.trim();
    var filteredById = Object.create(null);
    filtered.forEach(function (n) {
      filteredById[n.id] = n;
    });

    // Case A: search active -> direct matching elements
    if (q) {
      var shownSearch = filtered.slice(0, OVERVIEW_MAX_NODES);
      var shownSetS = Object.create(null);
      var nodesS = shownSearch.map(function (n) {
        shownSetS[n.id] = true;
        return {
          id: n.id,
          label: n.title,
          shortId: n.id,
          kind: "element",
          aspect: n.aspect,
          status: n.status,
          element_type: n.element_type,
          parent: n.parent,
          size: state.descCount[n.id] || 0,
          target: n.id,
          raw: n,
        };
      });
      var edgesS = bundleEdges(
        state.edges,
        function (id) {
          return shownSetS[id] ? id : null;
        },
        shownSetS
      );
      if (filtered.length > OVERVIEW_MAX_NODES) {
        nodesS.push({
          id: "__more__",
          label: "+" + (filtered.length - OVERVIEW_MAX_NODES) + " more",
          kind: "more",
          size: 0,
          status: "reviewed",
          target: null,
        });
      }
      return { nodes: nodesS, edges: edgesS, mode: "search" };
    }

    // Case B: project overview (one node per aspect)
    if (state.aspectFilter === "all" && state.drillPath.length === 0) {
      var agg = Object.create(null);
      var tallies = Object.create(null);
      filtered.forEach(function (n) {
        if (!agg[n.aspect]) {
          var niceTitle =
            state.aspectTitles[n.aspect] ||
            n.aspect
              .replace(/_/g, " ")
              .replace(/\b\w/g, function (c) {
                return c.toUpperCase();
              });
          agg[n.aspect] = {
            id: n.aspect,
            label: niceTitle,
            shortId: n.aspect.toUpperCase(),
            kind: "aspect",
            aspect: n.aspect,
            size: 0,
            status: "reviewed",
            target: n.aspect,
            tally: Object.create(null),
          };
          tallies[n.aspect] = agg[n.aspect].tally;
        }
        agg[n.aspect].size += 1;
        tallies[n.aspect][n.status] = (tallies[n.aspect][n.status] || 0) + 1;
      });
      var ordered = orderAspectNames(Object.keys(agg));
      var shownSetA = Object.create(null);
      var nodesA = ordered.map(function (a) {
        shownSetA[a] = true;
        agg[a].status = dominantStatus(tallies[a]);
        return agg[a];
      });
      var edgesA = bundleEdges(
        state.edges,
        function (id) {
          var node = filteredById[id];
          return node ? node.aspect : null;
        },
        shownSetA
      );
      return { nodes: nodesA, edges: edgesA, mode: "overview" };
    }

    // Case C: aspect or parent drill-down
    var activeParent = state.drillPath.length
      ? state.drillPath[state.drillPath.length - 1]
      : null;
    var activeAspect = state.aspectFilter !== "all"
      ? state.aspectFilter
      : activeParent && state.nodeById[activeParent]
      ? state.nodeById[activeParent].aspect
      : "all";

    var tops = [];
    if (activeParent) {
      var rawKids = state.childrenByParent[activeParent] || [];
      tops = rawKids
        .filter(function (id) {
          return Boolean(filteredById[id]);
        })
        .map(function (id) {
          return filteredById[id];
        });
    } else {
      tops = filtered.filter(function (n) {
        if (activeAspect !== "all" && n.aspect !== activeAspect) return false;
        var p = n.parent ? state.nodeById[n.parent] : null;
        return !p || p.aspect !== n.aspect || !filteredById[n.parent];
      });
    }
    tops.sort(function (a, b) {
      var db = state.descCount[b.id] || 0;
      var da = state.descCount[a.id] || 0;
      return db - da || a.id.localeCompare(b.id);
    });

    var truncated = tops.length > OVERVIEW_MAX_NODES;
    var shownTops = truncated ? tops.slice(0, OVERVIEW_MAX_NODES) : tops;
    var shownSetC = Object.create(null);
    var owner = Object.create(null);

    function markOwner(topId, curId) {
      if (owner[curId]) return;
      owner[curId] = topId;
      var kids = state.childrenByParent[curId];
      if (!kids) return;
      for (var i = 0; i < kids.length; i++) {
        markOwner(topId, kids[i]);
      }
    }

    var nodesC = shownTops.map(function (n) {
      shownSetC[n.id] = true;
      markOwner(n.id, n.id);
      return {
        id: n.id,
        label: n.title,
        shortId: n.id,
        kind: "element",
        aspect: n.aspect,
        status: n.status,
        element_type: n.element_type,
        parent: n.parent,
        size: state.descCount[n.id] || 0,
        target: n.id,
        raw: n,
      };
    });
    if (truncated) {
      nodesC.push({
        id: "__more__",
        label: "+" + (tops.length - OVERVIEW_MAX_NODES) + " more",
        kind: "more",
        size: 0,
        status: "reviewed",
        target: null,
      });
    }
    var edgesC = bundleEdges(
      state.edges,
      function (id) {
        if (owner[id]) return owner[id];
        return null;
      },
      shownSetC
    );
    return { nodes: nodesC, edges: edgesC, mode: activeParent ? "drill" : "aspect" };
  }

  function renderBreadcrumbs() {
    breadcrumbsNav.innerHTML = "";
    function addCrumb(label, isCurrent, onClick) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "se-crumb-btn" + (isCurrent ? " se-crumb-active" : "");
      btn.textContent = label;
      if (!isCurrent) {
        btn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          onClick();
        });
      }
      breadcrumbsNav.appendChild(btn);
    }
    function addSep() {
      var s = document.createElement("span");
      s.className = "se-crumb-sep";
      s.textContent = "›";
      breadcrumbsNav.appendChild(s);
    }

    var hasAspect = state.aspectFilter !== "all";
    addCrumb("All aspects", !hasAspect && state.drillPath.length === 0, function () {
      detachFollow();
      state.aspectFilter = "all";
      state.drillPath = [];
      aspectSelect.value = "all";
      renderCanvas();
      fitToView();
    });
    if (hasAspect) {
      addSep();
      addCrumb(
        state.aspectFilter.replace(/_/g, " "),
        state.drillPath.length === 0,
        function () {
          detachFollow();
          state.drillPath = [];
          renderCanvas();
          fitToView();
        }
      );
    }
    state.drillPath.forEach(function (pid, idx) {
      addSep();
      var isLast = idx === state.drillPath.length - 1;
      addCrumb(pid, isLast, function () {
        detachFollow();
        state.drillPath = state.drillPath.slice(0, idx + 1);
        renderCanvas();
        fitToView();
      });
    });
  }

  // Layered LR/TB layout with barycenter sorting for cleaner flow
  function computeLayeredLayout(nodes, edges, opts) {
    var direction = opts.direction || "LR";
    var rankGap = opts.rankGap || 120;
    var nodeGap = opts.nodeGap || 36;
    var sizeOf = opts.sizeOf;
    var positions = Object.create(null);
    var sizes = Object.create(null);
    var idSet = Object.create(null);
    nodes.forEach(function (n) {
      idSet[n.id] = true;
      sizes[n.id] = sizeOf(n);
    });

    // Edge-less fallback: gentle multi-column layout
    var activeEdges = edges.filter(function (e) {
      return idSet[e.source] && idSet[e.target] && e.source !== e.target;
    });
    if (activeEdges.length === 0) {
      var perRow = Math.max(1, Math.min(6, Math.ceil(Math.sqrt(nodes.length * 1.4))));
      var cx = 0;
      var cy = 0;
      var rowH = 0;
      nodes.forEach(function (n, idx) {
        var sz = sizes[n.id];
        if (idx > 0 && idx % perRow === 0) {
          cx = 0;
          cy += rowH + nodeGap + 18;
          rowH = 0;
        }
        positions[n.id] = { x: cx, y: cy };
        cx += sz.w + 48;
        if (sz.h > rowH) rowH = sz.h;
      });
      return { positions: positions, sizes: sizes };
    }

    // Longest-path rank (bounded to avoid cycles)
    var rank = Object.create(null);
    nodes.forEach(function (n) {
      rank[n.id] = 0;
    });
    var maxRankCap = Math.min(10, Math.max(1, nodes.length - 1));
    for (var pass = 0; pass < maxRankCap; pass++) {
      var changed = false;
      for (var i = 0; i < activeEdges.length; i++) {
        var e = activeEdges[i];
        var want = rank[e.source] + 1;
        if (want > rank[e.target] && want <= maxRankCap) {
          rank[e.target] = want;
          changed = true;
        }
      }
      if (!changed) break;
    }

    var layers = [];
    nodes.forEach(function (n) {
      var r = rank[n.id];
      if (!layers[r]) layers[r] = [];
      layers[r].push(n);
    });
    layers = layers.filter(Boolean);

    // Light barycenter pass to reduce crossings
    var adj = Object.create(null);
    nodes.forEach(function (n) {
      adj[n.id] = [];
    });
    activeEdges.forEach(function (e) {
      adj[e.source].push(e.target);
      adj[e.target].push(e.source);
    });
    for (var iter = 0; iter < 2; iter++) {
      var orderIndex = Object.create(null);
      layers.forEach(function (layer) {
        layer.forEach(function (n, idx) {
          orderIndex[n.id] = idx;
        });
      });
      layers.forEach(function (layer) {
        layer.sort(function (a, b) {
          var na = adj[a.id];
          var nb = adj[b.id];
          var ba = na.length
            ? na.reduce(function (s, id) {
                return s + (orderIndex[id] || 0);
              }, 0) / na.length
            : orderIndex[a.id] || 0;
          var bb = nb.length
            ? nb.reduce(function (s, id) {
                return s + (orderIndex[id] || 0);
              }, 0) / nb.length
            : orderIndex[b.id] || 0;
          return ba - bb || a.id.localeCompare(b.id);
        });
      });
    }

    // Center each rank perpendicular to flow direction
    if (direction === "TB") {
      var curY = 0;
      layers.forEach(function (layer) {
        var totalW = 0;
        var maxH = 0;
        layer.forEach(function (n, idx) {
          totalW += sizes[n.id].w + (idx > 0 ? nodeGap : 0);
          if (sizes[n.id].h > maxH) maxH = sizes[n.id].h;
        });
        var curX = -totalW / 2;
        layer.forEach(function (n) {
          var sz = sizes[n.id];
          positions[n.id] = { x: curX, y: curY + (maxH - sz.h) / 2 };
          curX += sz.w + nodeGap;
        });
        curY += maxH + rankGap;
      });
    } else {
      var curX = 0;
      layers.forEach(function (layer) {
        var totalH = 0;
        var maxW = 0;
        layer.forEach(function (n, idx) {
          totalH += sizes[n.id].h + (idx > 0 ? nodeGap : 0);
          if (sizes[n.id].w > maxW) maxW = sizes[n.id].w;
        });
        var curY = -totalH / 2;
        layer.forEach(function (n) {
          var sz = sizes[n.id];
          positions[n.id] = { x: curX + (maxW - sz.w) / 2, y: curY };
          curY += sz.h + nodeGap;
        });
        curX += maxW + rankGap;
      });
    }

    return { positions: positions, sizes: sizes };
  }

  function createNodeCard(n, variant) {
    var card = document.createElement("div");
    var isSelected = n.id === state.selectedId;
    card.className =
      "se-node se-node-" +
      variant +
      (n.kind === "aspect" ? " se-node-aspect" : "") +
      (n.kind === "more" ? " se-node-more" : "") +
      (isSelected ? " se-selected" : "");
    card.setAttribute("data-node-id", n.id);

    if (n.kind === "more") {
      card.textContent = n.label;
      return card;
    }

    if (variant === "class") {
      var header = document.createElement("div");
      header.className = "se-uml-header";
      var stereo = document.createElement("div");
      stereo.className = "se-uml-stereo";
      stereo.textContent =
        "«" + (n.element_type || n.aspect || "element") + "»";
      var cTitle = document.createElement("div");
      cTitle.className = "se-uml-title";
      cTitle.textContent = n.kind === "aspect" ? n.label : n.shortId;
      header.appendChild(stereo);
      header.appendChild(cTitle);
      card.appendChild(header);

      var body = document.createElement("div");
      body.className = "se-uml-body";
      var lines = [];
      if (n.kind === "aspect") {
        lines.push("+ elements: " + n.size);
        lines.push("+ status: " + n.status);
      } else {
        lines.push("+ status: " + n.status);
        if (n.aspect) lines.push("+ aspect: " + n.aspect);
        if (n.size > 0) lines.push("+ children: " + n.size);
      }
      lines.forEach(function (txt) {
        var row = document.createElement("div");
        row.className = "se-uml-row";
        row.textContent = txt;
        body.appendChild(row);
      });
      card.appendChild(body);
    } else if (variant === "er") {
      var erHead = document.createElement("div");
      erHead.className = "se-er-header";
      erHead.textContent = n.kind === "aspect" ? n.label.toUpperCase() : n.shortId;
      card.appendChild(erHead);

      var erBody = document.createElement("div");
      erBody.className = "se-er-body";
      var rows =
        n.kind === "aspect"
          ? [
              ["PK", "aspect", n.aspect],
              ["#", "elements", String(n.size)],
              ["ST", "status", n.status],
            ]
          : [
              ["PK", "id", n.shortId],
              ["ST", "status", n.status],
              ["AS", "aspect", n.aspect || "—"],
            ];
      if (n.kind !== "aspect" && n.parent) rows.push(["FK", "parent", n.parent]);
      rows.forEach(function (r) {
        var row = document.createElement("div");
        row.className = "se-er-row";
        var kSpan = document.createElement("span");
        kSpan.className = "se-er-key";
        kSpan.textContent = r[0];
        var fSpan = document.createElement("span");
        fSpan.className = "se-er-field";
        fSpan.textContent = r[1];
        var vSpan = document.createElement("span");
        vSpan.className = "se-er-val";
        vSpan.textContent = r[2];
        row.appendChild(kSpan);
        row.appendChild(fSpan);
        row.appendChild(vSpan);
        erBody.appendChild(row);
      });
      card.appendChild(erBody);
    } else if (n.kind === "aspect" && variant === "graph") {
      card.classList.add("se-uml-pkg");
      var tab = document.createElement("div");
      tab.className = "se-uml-pkg-tab";
      card.appendChild(tab);

      var stereoEl = document.createElement("div");
      stereoEl.className = "se-uml-pkg-stereo";
      stereoEl.textContent = "«spec::aspect»";
      card.appendChild(stereoEl);

      var pkgTitle = document.createElement("div");
      pkgTitle.className = "se-uml-pkg-title";
      pkgTitle.textContent = n.label;
      card.appendChild(pkgTitle);

      var pkgCount = document.createElement("div");
      pkgCount.className = "se-uml-pkg-count";
      var numSpan = document.createElement("span");
      numSpan.className = "se-uml-pkg-num";
      numSpan.textContent = n.size.toLocaleString();
      var unitSpan = document.createElement("span");
      unitSpan.className = "se-uml-pkg-unit";
      unitSpan.textContent = " elements";
      pkgCount.appendChild(numSpan);
      pkgCount.appendChild(unitSpan);
      card.appendChild(pkgCount);

      var exploreEl = document.createElement("div");
      exploreEl.className = "se-uml-pkg-explore";
      exploreEl.textContent = "Explore package ›";
      card.appendChild(exploreEl);
    } else if (n.kind === "aspect") {
      var top = document.createElement("div");
      top.className = "se-aspect-top";
      var nameEl = document.createElement("span");
      nameEl.className = "se-aspect-name";
      nameEl.textContent = n.label;
      var cntEl = document.createElement("span");
      cntEl.className = "se-aspect-count";
      cntEl.textContent = String(n.size);
      top.appendChild(nameEl);
      top.appendChild(cntEl);
      card.appendChild(top);

      var barWrap = document.createElement("div");
      barWrap.className = "se-aspect-bar";
      STATUS_ORDER.forEach(function (st) {
        var cnt = (n.tally && n.tally[st]) || 0;
        if (!cnt || !n.size) return;
        var seg = document.createElement("span");
        seg.style.width = ((cnt / n.size) * 100).toFixed(1) + "%";
        seg.style.backgroundColor = statusColor(st);
        seg.title = st + ": " + cnt;
        barWrap.appendChild(seg);
      });
      card.appendChild(barWrap);

      var foot = document.createElement("div");
      foot.className = "se-aspect-foot";
      var stBadge = document.createElement("span");
      stBadge.className = "se-badge se-badge-" + n.status;
      stBadge.textContent = n.status;
      var hint = document.createElement("span");
      hint.className = "se-aspect-hint";
      hint.textContent = "Click to explore →";
      foot.appendChild(stBadge);
      foot.appendChild(hint);
      card.appendChild(foot);
    } else {
      var head = document.createElement("div");
      head.className = "se-node-head";
      var idSpan = document.createElement("span");
      idSpan.className = "se-node-id";
      idSpan.textContent = n.shortId;
      var rightBadges = document.createElement("span");
      rightBadges.className = "se-node-badges";
      var badge = document.createElement("span");
      badge.className = "se-badge se-badge-" + n.status;
      badge.textContent = n.status;
      rightBadges.appendChild(badge);
      if (n.size > 0) {
        var drillBtn = document.createElement("button");
        drillBtn.type = "button";
        drillBtn.className = "se-node-drill-btn";
        drillBtn.title = "Expand " + n.size + " descendants";
        drillBtn.textContent = "↳ " + n.size;
        drillBtn.addEventListener("click", function (ev) {
          ev.stopPropagation();
          drillIntoElement(n.id);
        });
        rightBadges.appendChild(drillBtn);
      }
      head.appendChild(idSpan);
      head.appendChild(rightBadges);

      var titleDiv = document.createElement("div");
      titleDiv.className = "se-node-title";
      titleDiv.textContent = n.label;
      card.appendChild(head);
      card.appendChild(titleDiv);
    }

    card.addEventListener("click", function (ev) {
      ev.stopPropagation();
      if (n.kind === "aspect") {
        drillIntoAspect(n.target);
      } else if (n.kind === "element") {
        focusNode(n.id, true);
      }
    });
    if (n.kind === "element" && n.size > 0) {
      card.addEventListener("dblclick", function (ev) {
        ev.stopPropagation();
        drillIntoElement(n.id);
      });
    }
    return card;
  }

  function renderScopeEdges(variant) {
    resetEdgesSvgDefs();
    var sel = state.selectedId;
    var umlOverview =
      variant === "graph" &&
      state.aspectFilter === "all" &&
      state.drillPath.length === 0 &&
      !state.search.trim();
    var maxEdges = umlOverview ? 36 : 120;
    var drawnLabels = [];
    var nodeBoxes = [];
    if (umlOverview) {
      Object.keys(state.layout).forEach(function (nid) {
        var np = state.layout[nid];
        var ns = state.nodeSizes[nid];
        if (np && ns) {
          nodeBoxes.push({ x: np.x + ns.w / 2, y: np.y + ns.h / 2, w: ns.w + 8, h: ns.h + 24 });
        }
      });
    }

    function overlapsBox(lx, ly, lw, lh, list) {
      for (var i = 0; i < list.length; i++) {
        var b = list[i];
        if (Math.abs(lx - b.x) * 2 < lw + b.w && Math.abs(ly - b.y) * 2 < lh + b.h) {
          return true;
        }
      }
      return false;
    }

    var pairSeen = Object.create(null);
    var edges = state.scopeEdges.slice(0, maxEdges);
    edges.forEach(function (e) {
      var a = state.layout[e.source];
      var b = state.layout[e.target];
      var sa = state.nodeSizes[e.source];
      var sb = state.nodeSizes[e.target];
      if (!a || !b || !sa || !sb) return;

      var active = sel && (e.source === sel || e.target === sel);
      var pathD = "";
      var lx = 0;
      var ly = 0;

      if (umlOverview) {
        var pk = e.source < e.target ? e.source + "|" + e.target : e.target + "|" + e.source;
        var pIdx = pairSeen[pk] || 0;
        pairSeen[pk] = pIdx + 1;
        var colA = a.x < 100 ? 0 : 1;
        var colB = b.x < 100 ? 0 : 1;
        var rowDiff = Math.abs(a.y - b.y);
        var spread = (pIdx - 0.5) * 22;

        if (colA !== colB && rowDiff < 20) {
          // Same row: horizontal dashed dependency across center gap
          var sx = colA === 0 ? a.x + sa.w : a.x;
          var ex = colB === 0 ? b.x + sb.w : b.x;
          var sy = a.y + sa.h / 2 + (pIdx === 0 ? -12 : 16);
          var ey = b.y + sb.h / 2 + (pIdx === 0 ? -12 : 16);
          pathD = "M " + sx + " " + sy + " L " + ex + " " + ey;
          lx = (sx + ex) / 2;
          ly = (sy + ey) / 2;
        } else if (colA === colB && rowDiff < 290) {
          // Adjacent row, same column: vertical dashed arrow across rowGap
          var down = b.y > a.y;
          var vx = a.x + sa.w / 2 + (pIdx % 2 === 0 ? 0 : 28);
          var vsy = down ? a.y + sa.h : a.y;
          var vey = down ? b.y : b.y + sb.h;
          pathD = "M " + vx + " " + vsy + " L " + vx + " " + vey;
          lx = vx;
          ly = (vsy + vey) / 2;
        } else if (colA === colB) {
          // Non-adjacent row, same column: curve outside left or right margin
          var outerX = colA === 0 ? a.x - (90 + pIdx * 36) : a.x + sa.w + (90 + pIdx * 36);
          var osy = a.y + sa.h / 2;
          var oey = b.y + sb.h / 2;
          var ox1 = colA === 0 ? a.x : a.x + sa.w;
          var ox2 = colB === 0 ? b.x : b.x + sb.w;
          pathD =
            "M " + ox1 + " " + osy +
            " C " + outerX + " " + osy + ", " + outerX + " " + oey + ", " + ox2 + " " + oey;
          lx = 0.125 * ox1 + 0.75 * outerX + 0.125 * ox2;
          ly = (osy + oey) / 2;
        } else {
          // Diagonal cross-column curve through center gap
          var cx1 = colA === 0 ? a.x + sa.w : a.x;
          var cx2 = colB === 0 ? b.x + sb.w : b.x;
          var cy1 = a.y + sa.h / 2 + spread;
          var cy2 = b.y + sb.h / 2 - spread;
          var cmx = (cx1 + cx2) / 2;
          pathD =
            "M " + cx1 + " " + cy1 +
            " C " + cmx + " " + cy1 + ", " + cmx + " " + cy2 + ", " + cx2 + " " + cy2;
          lx = cmx;
          ly = (cy1 + cy2) / 2;
        }
      } else if (variant === "flowchart") {
        var x1 = a.x + sa.w / 2;
        var y1 = a.y + sa.h;
        var x2 = b.x + sb.w / 2;
        var y2 = b.y;
        var my = (y1 + y2) / 2;
        pathD =
          "M " + x1 + " " + y1 +
          " C " + x1 + " " + my + ", " + x2 + " " + my + ", " + x2 + " " + y2;
        lx = (x1 + x2) / 2;
        ly = my;
      } else if (variant === "mindmap") {
        var mcx1 = a.x + sa.w / 2;
        var mcy1 = a.y + sa.h / 2;
        var mcx2 = b.x + sb.w / 2;
        var mcy2 = b.y + sb.h / 2;
        var mx = (mcx1 + mcx2) / 2;
        var mm = (mcy1 + mcy2) / 2;
        pathD =
          "M " + mcx1 + " " + mcy1 +
          " Q " + mx * 0.65 + " " + mm * 0.65 + ", " + mcx2 + " " + mcy2;
        lx = mx;
        ly = mm;
      } else {
        var lx1 = a.x + sa.w;
        var ly1 = a.y + sa.h / 2;
        var lx2 = b.x;
        var ly2 = b.y + sb.h / 2;
        if (a.x > b.x) {
          lx1 = a.x;
          lx2 = b.x + sb.w;
        }
        var midX = (lx1 + lx2) / 2;
        pathD =
          "M " + lx1 + " " + ly1 +
          " C " + midX + " " + ly1 + ", " + midX + " " + ly2 + ", " + lx2 + " " + ly2;
        lx = midX;
        ly = (ly1 + ly2) / 2;
      }

      var path = svgEl("path", {
        d: pathD,
        class: umlOverview
          ? active
            ? "se-edge-line se-edge-uml se-edge-active"
            : "se-edge-line se-edge-uml"
          : active
          ? "se-edge-line se-edge-active"
          : "se-edge-line",
        "stroke-width": umlOverview ? "1.35" : Math.min(4, 1.2 + Math.log2(e.count + 1) * 0.6).toFixed(2),
        "marker-end": umlOverview
          ? "url(#se-uml-arrow)"
          : active
          ? "url(#se-arrow-active)"
          : "url(#se-arrow)",
      });
      edgesSvg.appendChild(path);

      if (e.count > 1 || umlOverview || active) {
        var labelText = umlOverview
          ? e.relType + " · " + e.count.toLocaleString() + " records"
          : (active ? e.relType + " " : "") + "×" + e.count;
        var lw = labelText.length * 6.2 + 12;
        var lh = 19;
        var placed = false;
        var offsets = umlOverview ? [0, -18, 18, -36, 36] : [0];
        for (var oi = 0; oi < offsets.length; oi++) {
          var candY = ly + offsets[oi];
          if (
            !overlapsBox(lx, candY, lw, lh, drawnLabels) &&
            (!umlOverview || !overlapsBox(lx, candY, lw, lh, nodeBoxes))
          ) {
            ly = candY;
            placed = true;
            break;
          }
        }
        if (placed && drawnLabels.length < 22) {
          drawnLabels.push({ x: lx, y: ly, w: lw, h: lh });
          edgesSvg.appendChild(
            svgEl("rect", {
              x: lx - lw / 2,
              y: ly - lh / 2,
              width: lw,
              height: lh,
              rx: 5,
              class: "se-edge-label-bg",
            })
          );
          edgesSvg.appendChild(
            svgEl(
              "text",
              {
                x: lx,
                y: ly + 3.5,
                "text-anchor": "middle",
                class: "se-edge-label-text",
              },
              labelText
            )
          );
        }
      }
    });
  }

  function renderMindmap(scope) {
    var rootLabel =
      state.drillPath.length > 0
        ? state.drillPath[state.drillPath.length - 1]
        : state.aspectFilter !== "all"
        ? state.aspectFilter
        : (state.meta && state.meta.repo_url
            ? state.meta.repo_url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "")
            : "Model");

    var rootW = 200;
    var rootH = 60;
    var rootCard = document.createElement("div");
    rootCard.className = "se-node se-node-mindmap-root";
    rootCard.style.left = -rootW / 2 + "px";
    rootCard.style.top = -rootH / 2 + "px";
    rootCard.style.width = rootW + "px";
    rootCard.style.height = rootH + "px";
    rootCard.textContent = rootLabel;
    nodesLayer.appendChild(rootCard);

    var n = scope.nodes.length;
    var ring1Max = Math.min(n, 14);
    var r1 = Math.max(250, ring1Max * 34);
    var r2 = r1 + 170;
    var minX = -rootW / 2;
    var minY = -rootH / 2;
    var maxX = rootW / 2;
    var maxY = rootH / 2;

    resetEdgesSvgDefs();
    scope.nodes.forEach(function (item, idx) {
      var inInner = idx < ring1Max;
      var ringCount = inInner ? ring1Max : Math.max(1, n - ring1Max);
      var ringIdx = inInner ? idx : idx - ring1Max;
      var radius = inInner ? r1 : r2;
      var angle = (2 * Math.PI * ringIdx) / ringCount - Math.PI / 2;
      var w = item.kind === "aspect" ? 190 : 184;
      var h = item.kind === "aspect" ? 72 : 58;
      var cx = Math.cos(angle) * radius;
      var cy = Math.sin(angle) * radius;
      var x = cx - w / 2;
      var y = cy - h / 2;
      state.layout[item.id] = { x: x, y: y };
      state.nodeSizes[item.id] = { w: w, h: h };

      var card = createNodeCard(item, "mindmap");
      card.style.left = x + "px";
      card.style.top = y + "px";
      card.style.width = w + "px";
      card.style.height = h + "px";
      nodesLayer.appendChild(card);
      nodeDomById[item.id] = card;

      // Branch curve from center
      var ctrlX = cx * 0.45;
      var ctrlY = cy * 0.15;
      edgesSvg.appendChild(
        svgEl("path", {
          d: "M 0 0 Q " + ctrlX + " " + ctrlY + ", " + cx + " " + cy,
          class: "se-edge-line se-mindmap-branch",
          stroke: statusColor(item.status),
        })
      );

      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x + w > maxX) maxX = x + w;
      if (y + h > maxY) maxY = y + h;
    });

    setWorldBounds(minX, minY, maxX, maxY, 120);
  }

  function renderStateDiagram(filtered) {
    var counts = Object.create(null);
    filtered.forEach(function (n) {
      counts[n.status] = (counts[n.status] || 0) + 1;
    });
    var statuses = STATUS_ORDER.concat(
      Object.keys(counts).filter(function (s) {
        return STATUS_ORDER.indexOf(s) === -1;
      })
    ).filter(function (s) {
      return Boolean(counts[s]);
    });

    var W = 176;
    var H = 74;
    var gap = 96;
    resetEdgesSvgDefs();

    // Start circle
    var startX = -86;
    var midY = H / 2;
    edgesSvg.appendChild(svgEl("circle", { cx: startX, cy: midY, r: 10, class: "se-state-start" }));
    if (statuses.length > 0) {
      edgesSvg.appendChild(
        svgEl("path", {
          d: "M " + (startX + 10) + " " + midY + " L 0 " + midY,
          class: "se-edge-line se-edge-active",
          "marker-end": "url(#se-arrow-active)",
        })
      );
    }

    var x = 0;
    statuses.forEach(function (st) {
      var card = document.createElement("div");
      card.className = "se-node se-node-state";
      card.style.left = x + "px";
      card.style.top = "0px";
      card.style.width = W + "px";
      card.style.height = H + "px";
      card.style.borderColor = statusColor(st);
      var titleEl = document.createElement("div");
      titleEl.className = "se-state-title";
      titleEl.textContent = st;
      var cntEl = document.createElement("div");
      cntEl.className = "se-state-count";
      cntEl.textContent = counts[st] + " elements";
      card.appendChild(titleEl);
      card.appendChild(cntEl);
      card.addEventListener("click", function (ev) {
        ev.stopPropagation();
        state.statusFilter = state.statusFilter === st ? "all" : st;
        statusSelect.value = state.statusFilter;
        renderCanvas();
        fitToView();
      });
      nodesLayer.appendChild(card);
      state.layout[st] = { x: x, y: 0 };
      state.nodeSizes[st] = { w: W, h: H };
      x += W + gap;
    });

    // Aggregate cross-status transitions from real edges
    var trans = Object.create(null);
    var fById = Object.create(null);
    filtered.forEach(function (n) {
      fById[n.id] = n;
    });
    state.edges.forEach(function (e) {
      var a = fById[e.source];
      var b = fById[e.target];
      if (!a || !b || a.status === b.status) return;
      var k = a.status + "->" + b.status;
      trans[k] = (trans[k] || 0) + 1;
    });
    var tKeys = Object.keys(trans).sort(function (a, b) {
      return trans[b] - trans[a];
    });
    tKeys.slice(0, 20).forEach(function (k, idx) {
      var parts = k.split("->");
      var pa = state.layout[parts[0]];
      var pb = state.layout[parts[1]];
      if (!pa || !pb) return;
      var x1 = pa.x + W / 2;
      var x2 = pb.x + W / 2;
      var above = idx % 2 === 0;
      var sy = above ? 0 : H;
      var cy = above ? -70 - Math.abs(x2 - x1) * 0.14 : H + 70 + Math.abs(x2 - x1) * 0.14;
      edgesSvg.appendChild(
        svgEl("path", {
          d: "M " + x1 + " " + sy + " C " + x1 + " " + cy + ", " + x2 + " " + cy + ", " + x2 + " " + sy,
          class: "se-edge-line",
          "marker-end": "url(#se-arrow)",
        })
      );
      var lx = (x1 + x2) / 2;
      var ly = 0.25 * sy + 0.75 * cy;
      var txt = "×" + trans[k];
      edgesSvg.appendChild(
        svgEl("rect", {
          x: lx - 22,
          y: ly - 9,
          width: 44,
          height: 18,
          rx: 9,
          class: "se-edge-label-bg",
        })
      );
      edgesSvg.appendChild(
        svgEl("text", { x: lx, y: ly + 3.5, "text-anchor": "middle", class: "se-edge-label-text" }, txt)
      );
    });

    setWorldBounds(-110, -140, Math.max(400, x - gap), H + 140, 80);
  }

  function renderSequence(scope) {
    // Pick up to 10 participants (aspects in overview, top-connected elements in aspect view)
    var parts = scope.nodes
      .filter(function (n) {
        return n.kind !== "more";
      })
      .slice();
    if (scope.mode !== "overview") {
      parts.sort(function (a, b) {
        return (state.incidentCount[b.id] || 0) - (state.incidentCount[a.id] || 0);
      });
    }
    parts = parts.slice(0, 10);
    var pMap = Object.create(null);
    var boxW = 160;
    var boxH = 48;
    var colGap = 48;
    var msgs = scope.edges
      .filter(function (e) {
        return parts.some(function (p) { return p.id === e.source; }) &&
          parts.some(function (p) { return p.id === e.target; });
      })
      .slice(0, 22);
    var totalH = boxH + 64 + Math.max(1, msgs.length) * 44 + 40;

    resetEdgesSvgDefs();
    parts.forEach(function (p, idx) {
      var x = idx * (boxW + colGap);
      var cx = x + boxW / 2;
      pMap[p.id] = cx;
      var card = document.createElement("div");
      card.className = "se-node se-node-seq";
      card.style.left = x + "px";
      card.style.top = "0px";
      card.style.width = boxW + "px";
      card.style.height = boxH + "px";
      card.textContent = p.kind === "aspect" ? p.label : p.shortId;
      card.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (p.kind === "aspect") drillIntoAspect(p.target);
        else focusNode(p.id, true);
      });
      nodesLayer.appendChild(card);
      nodeDomById[p.id] = card;
      state.layout[p.id] = { x: x, y: 0 };
      state.nodeSizes[p.id] = { w: boxW, h: boxH };

      edgesSvg.appendChild(
        svgEl("line", {
          x1: cx,
          y1: boxH,
          x2: cx,
          y2: totalH,
          class: "se-seq-lifeline",
        })
      );
    });

    msgs.forEach(function (m, idx) {
      var y = boxH + 46 + idx * 44;
      var x1 = pMap[m.source];
      var x2 = pMap[m.target];
      edgesSvg.appendChild(
        svgEl("line", {
          x1: x1,
          y1: y,
          x2: x2,
          y2: y,
          class: "se-edge-line se-edge-active",
          "marker-end": "url(#se-arrow-active)",
        })
      );
      var lbl = m.relType + " ×" + m.count;
      var lx = (x1 + x2) / 2;
      var lw = lbl.length * 6.3 + 12;
      edgesSvg.appendChild(
        svgEl("rect", { x: lx - lw / 2, y: y - 22, width: lw, height: 17, rx: 8, class: "se-edge-label-bg" })
      );
      edgesSvg.appendChild(
        svgEl("text", { x: lx, y: y - 10, "text-anchor": "middle", class: "se-edge-label-text" }, lbl)
      );
    });

    var maxX = Math.max(400, parts.length * (boxW + colGap) - colGap);
    setWorldBounds(0, 0, maxX, totalH, 90);
  }

  function renderTimeline(scope) {
    var items = scope.nodes.filter(function (n) { return n.kind !== "more"; }).slice(0, 28);
    var spacing = 210;
    var axisY = 0;
    var cardW = 190;
    var cardH = 68;
    var totalW = Math.max(600, items.length * spacing);

    resetEdgesSvgDefs();
    edgesSvg.appendChild(
      svgEl("line", { x1: -40, y1: axisY, x2: totalW + 40, y2: axisY, class: "se-timeline-axis" })
    );

    items.forEach(function (item, idx) {
      var cx = 90 + idx * spacing;
      var above = idx % 2 === 0;
      var y = above ? axisY - 56 - cardH : axisY + 56;
      edgesSvg.appendChild(
        svgEl("line", {
          x1: cx,
          y1: axisY,
          x2: cx,
          y2: above ? y + cardH : y,
          class: "se-edge-line",
        })
      );
      edgesSvg.appendChild(
        svgEl("circle", {
          cx: cx,
          cy: axisY,
          r: 7,
          fill: statusColor(item.status),
          stroke: "#ffffff",
          "stroke-width": 2,
        })
      );
      var card = createNodeCard(item, "timeline");
      card.style.left = cx - cardW / 2 + "px";
      card.style.top = y + "px";
      card.style.width = cardW + "px";
      card.style.height = cardH + "px";
      nodesLayer.appendChild(card);
      nodeDomById[item.id] = card;
      state.layout[item.id] = { x: cx - cardW / 2, y: y };
      state.nodeSizes[item.id] = { w: cardW, h: cardH };
    });

    setWorldBounds(-40, -56 - cardH, totalW + 40, 56 + cardH, 80);
  }

  function renderGantt(scope) {
    var items = scope.nodes.filter(function (n) { return n.kind !== "more"; }).slice(0, 32);
    var labelCol = 210;
    var rowH = 38;
    var chartW = 760;
    var totalH = 44 + items.length * rowH;

    resetEdgesSvgDefs();
    // Vertical grid ticks
    for (var t = 0; t <= 4; t++) {
      var gx = labelCol + (chartW * t) / 4;
      edgesSvg.appendChild(svgEl("line", { x1: gx, y1: 24, x2: gx, y2: totalH, class: "se-gantt-grid" }));
      edgesSvg.appendChild(
        svgEl("text", { x: gx, y: 16, "text-anchor": "middle", class: "se-edge-label-text" }, "Phase " + (t + 1))
      );
    }

    var maxSize = Math.max.apply(
      null,
      [1].concat(items.map(function (it) { return it.size || 1; }))
    );

    items.forEach(function (item, idx) {
      var y = 34 + idx * rowH;
      var lbl = document.createElement("button");
      lbl.type = "button";
      lbl.className = "se-gantt-label";
      lbl.style.left = "0px";
      lbl.style.top = y + "px";
      lbl.style.width = labelCol - 12 + "px";
      lbl.textContent = item.kind === "aspect" ? item.label : item.shortId + " " + item.label;
      lbl.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (item.kind === "aspect") drillIntoAspect(item.target);
        else focusNode(item.id, true);
      });
      nodesLayer.appendChild(lbl);

      var frac = Math.min(1, Math.max(0.18, Math.sqrt((item.size || 1) / maxSize)));
      var barW = Math.max(96, frac * (chartW * 0.62));
      var barX = labelCol + (idx / Math.max(1, items.length)) * (chartW - barW);
      var bar = document.createElement("div");
      bar.className = "se-gantt-bar";
      bar.style.left = barX + "px";
      bar.style.top = y + 5 + "px";
      bar.style.width = barW + "px";
      bar.style.backgroundColor = statusColor(item.status);
      bar.title = item.label + " (" + item.status + ")";
      bar.textContent = item.status + (item.size ? " · " + item.size : "");
      bar.addEventListener("click", function (ev) {
        ev.stopPropagation();
        if (item.kind === "aspect") drillIntoAspect(item.target);
        else focusNode(item.id, true);
      });
      nodesLayer.appendChild(bar);
      state.layout[item.id] = { x: barX, y: y };
      state.nodeSizes[item.id] = { w: barW, h: 28 };
    });

    setWorldBounds(0, 0, labelCol + chartW + 20, totalH, 70);
  }

  function renderPie(filtered) {
    var counts = Object.create(null);
    filtered.forEach(function (n) {
      counts[n.status] = (counts[n.status] || 0) + 1;
    });
    var slices = Object.keys(counts)
      .map(function (k) { return { label: k, count: counts[k] }; })
      .sort(function (a, b) { return b.count - a.count || a.label.localeCompare(b.label); });
    var total = slices.reduce(function (s, x) { return s + x.count; }, 0) || 1;
    var R = 160;
    var innerR = 78;
    resetEdgesSvgDefs();

    var angle = -Math.PI / 2;
    slices.forEach(function (sl, i) {
      var frac = sl.count / total;
      var sweep = frac * Math.PI * 2;
      var color = STATUS_COLORS[sl.label] || CHART_COLORS[i % CHART_COLORS.length];
      if (slices.length === 1) {
        edgesSvg.appendChild(svgEl("circle", { cx: 0, cy: 0, r: R, fill: color }));
      } else {
        var x1 = R * Math.cos(angle);
        var y1 = R * Math.sin(angle);
        var x2 = R * Math.cos(angle + sweep);
        var y2 = R * Math.sin(angle + sweep);
        var ix1 = innerR * Math.cos(angle + sweep);
        var iy1 = innerR * Math.sin(angle + sweep);
        var ix2 = innerR * Math.cos(angle);
        var iy2 = innerR * Math.sin(angle);
        var large = sweep > Math.PI ? 1 : 0;
        var d =
          "M " + x1.toFixed(2) + " " + y1.toFixed(2) +
          " A " + R + " " + R + " 0 " + large + " 1 " + x2.toFixed(2) + " " + y2.toFixed(2) +
          " L " + ix1.toFixed(2) + " " + iy1.toFixed(2) +
          " A " + innerR + " " + innerR + " 0 " + large + " 0 " + ix2.toFixed(2) + " " + iy2.toFixed(2) + " Z";
        edgesSvg.appendChild(svgEl("path", { d: d, fill: color, stroke: "#ffffff", "stroke-width": 2 }));
      }
      angle += sweep;

      var ly = -R + 24 + i * 30;
      edgesSvg.appendChild(svgEl("rect", { x: R + 48, y: ly - 10, width: 14, height: 14, rx: 3, fill: color }));
      edgesSvg.appendChild(
        svgEl(
          "text",
          { x: R + 70, y: ly + 1, class: "se-chart-text" },
          sl.label + " · " + sl.count + " (" + Math.round(frac * 100) + "%)"
        )
      );
    });

    edgesSvg.appendChild(
      svgEl("text", { x: 0, y: -4, "text-anchor": "middle", class: "se-chart-total" }, String(total))
    );
    edgesSvg.appendChild(
      svgEl("text", { x: 0, y: 18, "text-anchor": "middle", class: "se-edge-label-text" }, "elements")
    );
    setWorldBounds(-R - 20, -R - 20, R + 280, R + 20, 80);
  }

  function renderSankey(scope) {
    var flows = scope.edges.slice(0, 18);
    resetEdgesSvgDefs();
    if (!flows.length) {
      edgesSvg.appendChild(
        svgEl("text", { x: 240, y: 120, "text-anchor": "middle", class: "se-chart-text" }, "No cross-element links in current scope.")
      );
      setWorldBounds(0, 0, 480, 240, 80);
      return;
    }

    var leftTotals = Object.create(null);
    var rightTotals = Object.create(null);
    flows.forEach(function (f) {
      leftTotals[f.source] = (leftTotals[f.source] || 0) + f.count;
      rightTotals[f.target] = (rightTotals[f.target] || 0) + f.count;
    });
    var leftIds = Object.keys(leftTotals).sort(function (a, b) { return leftTotals[b] - leftTotals[a]; });
    var rightIds = Object.keys(rightTotals).sort(function (a, b) { return rightTotals[b] - rightTotals[a]; });

    var maxTotal = Math.max(
      leftIds.reduce(function (s, id) { return s + leftTotals[id]; }, 0),
      rightIds.reduce(function (s, id) { return s + rightTotals[id]; }, 0)
    );
    var heightBudget = 440;
    var scale = Math.min(28, heightBudget / Math.max(1, maxTotal));
    var gap = 14;
    var lx = 170;
    var rx = 590;
    var colW = 22;

    var leftPos = Object.create(null);
    var cy = 0;
    leftIds.forEach(function (id, i) {
      var h = Math.max(14, leftTotals[id] * scale);
      var color = CHART_COLORS[i % CHART_COLORS.length];
      edgesSvg.appendChild(svgEl("rect", { x: lx, y: cy, width: colW, height: h, rx: 4, fill: color }));
      edgesSvg.appendChild(
        svgEl("text", { x: lx - 10, y: cy + h / 2 + 4, "text-anchor": "end", class: "se-chart-text" }, id + " (" + leftTotals[id] + ")")
      );
      leftPos[id] = { y: cy, offset: 0, h: h, color: color };
      cy += h + gap;
    });
    var totalH = cy;

    var rightPos = Object.create(null);
    cy = 0;
    rightIds.forEach(function (id, i) {
      var h = Math.max(14, rightTotals[id] * scale);
      var color = CHART_COLORS[(i + 3) % CHART_COLORS.length];
      edgesSvg.appendChild(svgEl("rect", { x: rx, y: cy, width: colW, height: h, rx: 4, fill: color }));
      edgesSvg.appendChild(
        svgEl("text", { x: rx + colW + 10, y: cy + h / 2 + 4, class: "se-chart-text" }, id + " (" + rightTotals[id] + ")")
      );
      rightPos[id] = { y: cy, offset: 0, h: h };
      cy += h + gap;
    });
    if (cy > totalH) totalH = cy;

    flows.forEach(function (f) {
      var lp = leftPos[f.source];
      var rp = rightPos[f.target];
      var fh = Math.max(3, f.count * scale);
      var y1 = lp.y + lp.offset + fh / 2;
      var y2 = rp.y + rp.offset + fh / 2;
      lp.offset += Math.min(fh, lp.h - lp.offset);
      rp.offset += Math.min(fh, rp.h - rp.offset);
      var mx = (lx + colW + rx) / 2;
      edgesSvg.appendChild(
        svgEl("path", {
          d: "M " + (lx + colW) + " " + y1 + " C " + mx + " " + y1 + ", " + mx + " " + y2 + ", " + rx + " " + y2,
          fill: "none",
          stroke: lp.color,
          "stroke-opacity": "0.35",
          "stroke-width": Math.max(2, Math.min(36, fh)),
        })
      );
    });

    setWorldBounds(0, 0, rx + colW + 180, totalH, 80);
  }

  function renderCanvas() {
    var filtered = getFilteredNodes();
    var byAspect = Object.create(null);
    state.nodes.forEach(function (n) {
      if (state.statusFilter !== "all" && n.status !== state.statusFilter) return;
      if (state.search.trim()) {
        var q = state.search.trim().toLowerCase();
        if (
          n.id.toLowerCase().indexOf(q) === -1 &&
          n.title.toLowerCase().indexOf(q) === -1 &&
          n.aspect.toLowerCase().indexOf(q) === -1
        ) {
          return;
        }
      }
      if (!byAspect[n.aspect]) byAspect[n.aspect] = [];
      byAspect[n.aspect].push(n);
    });
    var aspectNames = orderAspectNames(Object.keys(byAspect));
    renderTree(byAspect, aspectNames);
    renderBreadcrumbs();

    var scope = buildScopeGraph(filtered);
    state.scopeNodes = scope.nodes;
    state.scopeEdges = scope.edges;
    decorLayer.innerHTML = "";
    nodesLayer.innerHTML = "";
    nodeDomById = Object.create(null);
    state.layout = Object.create(null);
    state.nodeSizes = Object.create(null);

    var dt = state.diagramType;
    if (dt === "mindmap") {
      renderMindmap(scope);
      updateSelectionHighlight();
      return;
    }
    if (dt === "state") {
      renderStateDiagram(filtered);
      return;
    }
    if (dt === "sequence") {
      renderSequence(scope);
      return;
    }
    if (dt === "timeline") {
      renderTimeline(scope);
      return;
    }
    if (dt === "gantt") {
      renderGantt(scope);
      return;
    }
    if (dt === "pie") {
      renderPie(filtered);
      return;
    }
    if (dt === "sankey") {
      renderSankey(scope);
      return;
    }

    // UML 2.5.1 Package Diagram (2-column vertical layout) for default Project Overview
    var umlOverview = dt === "graph" && scope.mode === "overview";
    function sizeFor(n) {
      if (n.kind === "more") return { w: 132, h: 42 };
      if (dt === "class") return { w: 220, h: n.kind === "aspect" ? 104 : n.size > 0 ? 116 : 98 };
      if (dt === "er") return { w: 230, h: n.kind === "aspect" ? 108 : n.parent ? 124 : 104 };
      if (umlOverview && n.kind === "aspect") return { w: 256, h: 152 };
      if (n.kind === "aspect") return { w: 196, h: 88 };
      return { w: 222, h: 74 };
    }

    var laid;
    if (umlOverview) {
      laid = { positions: Object.create(null), sizes: Object.create(null) };
      var pkgW = 256;
      var pkgH = 152;
      var colGap = 156;
      var rowGap = 92;
      scope.nodes.forEach(function (n, idx) {
        var col = idx % 2;
        var row = Math.floor(idx / 2);
        var sz = sizeFor(n);
        laid.positions[n.id] = { x: col * (pkgW + colGap), y: row * (pkgH + rowGap) };
        laid.sizes[n.id] = sz;
      });
      var badge = document.createElement("div");
      badge.className = "se-uml-profile-badge";
      badge.style.left = "-180px";
      badge.style.top = "-62px";
      badge.textContent = "UML 2.5.1  spec profile";
      decorLayer.appendChild(badge);
    } else {
      laid = computeLayeredLayout(scope.nodes, scope.edges, {
        direction: dt === "flowchart" ? "TB" : "LR",
        rankGap: dt === "flowchart" ? 96 : 116,
        nodeGap: 30,
        sizeOf: sizeFor,
      });
    }

    var minX = Infinity;
    var minY = Infinity;
    var maxX = -Infinity;
    var maxY = -Infinity;
    scope.nodes.forEach(function (n) {
      var pos = laid.positions[n.id];
      var sz = laid.sizes[n.id];
      if (!pos || !sz) return;
      state.layout[n.id] = pos;
      state.nodeSizes[n.id] = sz;
      var card = createNodeCard(n, dt);
      card.style.left = pos.x + "px";
      card.style.top = pos.y + "px";
      card.style.width = sz.w + "px";
      card.style.height = sz.h + "px";
      nodesLayer.appendChild(card);
      nodeDomById[n.id] = card;
      if (pos.x < minX) minX = pos.x;
      if (pos.y < minY) minY = pos.y;
      if (pos.x + sz.w > maxX) maxX = pos.x + sz.w;
      if (pos.y + sz.h > maxY) maxY = pos.y + sz.h;
    });

    setWorldBounds(
      umlOverview ? minX - 180 : minX,
      umlOverview ? minY - 68 : minY,
      umlOverview ? maxX + 180 : maxX,
      umlOverview ? maxY + 32 : maxY,
      100
    );
    renderScopeEdges(dt);
    updateSelectionHighlight();
  }

  function renderTree(byAspect, aspectNames) {
    treeEl.innerHTML = "";
    aspectNames.forEach(function (aspect) {
      var list = byAspect[aspect];
      var grp = document.createElement("div");
      grp.className = "se-tree-group";

      var btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "se-tree-group-btn" + (state.aspectFilter === aspect ? " se-selected" : "");
      var labelSpan = document.createElement("span");
      labelSpan.textContent = (state.collapsedTree[aspect] ? "▸ " : "▾ ") + aspect;
      var cntSpan = document.createElement("span");
      cntSpan.className = "se-tree-count";
      cntSpan.textContent = String(list.length);
      btn.appendChild(labelSpan);
      btn.appendChild(cntSpan);
      btn.addEventListener("click", function () {
        state.collapsedTree[aspect] = !state.collapsedTree[aspect];
        drillIntoAspect(aspect);
      });
      grp.appendChild(btn);

      if (!state.collapsedTree[aspect]) {
        var items = document.createElement("div");
        items.className = "se-tree-items";
        list.slice(0, 120).forEach(function (n) {
          var row = document.createElement("button");
          row.type = "button";
          row.className =
            "se-tree-item" + (n.id === state.selectedId ? " se-selected" : "");
          row.setAttribute("data-id", n.id);
          var idSpan = document.createElement("span");
          idSpan.className = "se-tree-id";
          idSpan.textContent = n.id;
          var tSpan = document.createElement("span");
          tSpan.className = "se-tree-title";
          tSpan.textContent = n.title;
          row.appendChild(idSpan);
          row.appendChild(tSpan);
          row.addEventListener("click", function () {
            if (state.aspectFilter !== n.aspect) {
              state.aspectFilter = n.aspect;
              state.drillPath = [];
              aspectSelect.value = n.aspect;
              renderCanvas();
            }
            focusNode(n.id, true);
          });
          items.appendChild(row);
        });
        grp.appendChild(items);
      }
      treeEl.appendChild(grp);
    });
  }

  // Right Inspector with Follow-mode Close & Scroll Sync
  var applyingRemoteInspectorScroll = false;
  var lastInspectorScrollSent = 0;
  var inspectorScrollTimer = null;
  var pendingInspectorScroll = null;

  function getCurrentFocusPayload() {
    var maxScroll = Math.max(0, inspector.scrollHeight - inspector.clientHeight);
    var scrollTop = inspector.scrollTop || 0;
    return {
      element_id: state.selectedId,
      scrollTop: scrollTop,
      scrollRatio: maxScroll > 0 ? scrollTop / maxScroll : 0,
    };
  }

  function sendInspectorScrollNow() {
    lastInspectorScrollSent = Date.now();
    if (inspectorScrollTimer) {
      clearTimeout(inspectorScrollTimer);
      inspectorScrollTimer = null;
    }
    if (!state.selectedId) return;
    sendEvent("focus", getCurrentFocusPayload());
  }

  function scheduleInspectorScrollBroadcast() {
    var now = Date.now();
    var elapsed = now - lastInspectorScrollSent;
    if (elapsed >= 80) {
      sendInspectorScrollNow();
    } else if (!inspectorScrollTimer) {
      inspectorScrollTimer = setTimeout(function () {
        inspectorScrollTimer = null;
        sendInspectorScrollNow();
      }, 80 - elapsed);
    }
  }

  function applyInspectorScroll(scrollTop, scrollRatio) {
    var hasRatio = typeof scrollRatio === "number" && isFinite(scrollRatio);
    var hasTop = typeof scrollTop === "number" && isFinite(scrollTop);
    if (!hasRatio && !hasTop) return;
    var maxScroll = Math.max(0, inspector.scrollHeight - inspector.clientHeight);
    var target =
      hasRatio && maxScroll > 0 ? scrollRatio * maxScroll : hasTop ? scrollTop : 0;
    applyingRemoteInspectorScroll = true;
    inspector.scrollTop = Math.max(0, Math.min(maxScroll || target, target));
    var clearFlag = function () {
      applyingRemoteInspectorScroll = false;
    };
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(clearFlag);
    } else {
      setTimeout(clearFlag, 0);
    }
  }

  inspector.addEventListener("scroll", function () {
    if (applyingRemoteInspectorScroll || !state.selectedId) return;
    scheduleInspectorScrollBroadcast();
  });

  function closeInspector(broadcast) {
    pendingInspectorScroll = null;
    if (inspectorScrollTimer) {
      clearTimeout(inspectorScrollTimer);
      inspectorScrollTimer = null;
    }
    state.selectedId = null;
    workspace.classList.remove("se-inspector-open");
    inspector.innerHTML = "";
    updateSelectionHighlight();
    if (broadcast) {
      sendEvent("focus", { element_id: null, closed: true });
    }
  }

  function openInspector(elementId) {
    workspace.classList.add("se-inspector-open");
    var summary = state.nodeById[elementId];
    inspector.innerHTML = "";

    var hdr = document.createElement("div");
    hdr.className = "se-inspector-header";
    var info = document.createElement("div");
    var titleEl = document.createElement("div");
    titleEl.style.fontWeight = "700";
    titleEl.textContent = elementId + (summary ? " — " + summary.title : "");
    var metaLine = document.createElement("div");
    metaLine.style.marginTop = "4px";
    if (summary) {
      var sb = document.createElement("span");
      sb.className = "se-badge se-badge-" + summary.status;
      sb.textContent = summary.status;
      metaLine.appendChild(sb);
      var ab = document.createElement("span");
      ab.className = "se-badge";
      ab.style.marginLeft = "6px";
      ab.textContent = summary.aspect;
      metaLine.appendChild(ab);
    }
    info.appendChild(titleEl);
    info.appendChild(metaLine);
    var closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "se-icon-btn";
    closeBtn.textContent = "✕";
    closeBtn.addEventListener("click", function () {
      closeInspector(true);
    });
    hdr.appendChild(info);
    hdr.appendChild(closeBtn);
    inspector.appendChild(hdr);

    var bodyDiv = document.createElement("div");
    bodyDiv.className = "se-inspector-body";
    bodyDiv.textContent = "Loading spec…";
    inspector.appendChild(bodyDiv);

    var outs = state.outEdges[elementId] || [];
    var ins = state.inEdges[elementId] || [];
    if (outs.length || ins.length) {
      var relBox = document.createElement("div");
      relBox.className = "se-rel-section";
      if (outs.length) {
        var ot = document.createElement("div");
        ot.className = "se-rel-title";
        ot.textContent = "Depends on / Derived from (" + outs.length + ")";
        relBox.appendChild(ot);
        var oc = document.createElement("div");
        oc.className = "se-rel-chips";
        outs.slice(0, 30).forEach(function (e) {
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "se-rel-chip";
          chip.textContent = e.type + " → " + e.target;
          chip.addEventListener("click", function () {
            focusNode(e.target, true);
          });
          oc.appendChild(chip);
        });
        relBox.appendChild(oc);
      }
      if (ins.length) {
        var it = document.createElement("div");
        it.className = "se-rel-title";
        it.style.marginTop = outs.length ? "10px" : "0";
        it.textContent = "Referenced by (" + ins.length + ")";
        relBox.appendChild(it);
        var ic = document.createElement("div");
        ic.className = "se-rel-chips";
        ins.slice(0, 30).forEach(function (e) {
          var chip = document.createElement("button");
          chip.type = "button";
          chip.className = "se-rel-chip";
          chip.textContent = e.source + " (" + e.type + ")";
          chip.addEventListener("click", function () {
            focusNode(e.source, true);
          });
          ic.appendChild(chip);
        });
        relBox.appendChild(ic);
      }
      inspector.appendChild(relBox);
    }

    fetch(
      "/api/v1/snapshots/" +
        encodeURIComponent(snapshotId) +
        "/element/" +
        encodeURIComponent(elementId)
    )
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        if (state.selectedId !== elementId) return;
        if (data && data.ok && typeof data.html === "string") {
          bodyDiv.innerHTML = data.html;
          if (pendingInspectorScroll && pendingInspectorScroll.element_id === elementId) {
            applyInspectorScroll(
              pendingInspectorScroll.scrollTop,
              pendingInspectorScroll.scrollRatio
            );
            pendingInspectorScroll = null;
          }
        } else {
          bodyDiv.textContent = "Could not load element details.";
        }
      })
      .catch(function () {
        if (state.selectedId === elementId) {
          bodyDiv.textContent = "Could not load element details.";
        }
      });
  }

  // Team Presence Bar
  function renderBar() {
    var ids = Object.keys(state.participants);
    dot.className =
      "se-status-dot " + (state.connected ? "se-live" : "se-readonly");
    statusLabel.textContent = state.connected
      ? ids.length + " live"
      : state.readonlyReason || "Read-only";

    viewerList.innerHTML = "";
    ids.forEach(function (id) {
      var p = state.participants[id];
      if (!p) return;
      var color = safeColor(p.color);
      var displayName = p.display_name || "Guest";

      if (id === sessionId) {
        var selfChip = document.createElement("span");
        selfChip.className = "se-viewer-chip";
        var selfAv = document.createElement("span");
        selfAv.className = "se-avatar";
        selfAv.style.backgroundColor = color;
        selfAv.textContent = initials(displayName);
        selfChip.appendChild(selfAv);
        var selfNm = document.createElement("span");
        selfNm.textContent = displayName;
        selfChip.appendChild(selfNm);
        var selfTag = document.createElement("span");
        selfTag.className = "se-self-tag";
        selfTag.textContent = "(you)";
        selfChip.appendChild(selfTag);
        viewerList.appendChild(selfChip);
        return;
      }

      var isFollowing = state.followingId === id;
      var chipBtn = document.createElement("button");
      chipBtn.type = "button";
      chipBtn.className =
        "se-viewer-chip se-viewer-chip-btn" + (isFollowing ? " se-following" : "");
      chipBtn.title = isFollowing
        ? "Stop following " + displayName
        : "Click to jump to & follow " + displayName;
      if (isFollowing) {
        chipBtn.style.borderColor = color;
        chipBtn.style.boxShadow = "0 0 0 2px " + color + "33";
      }

      var av = document.createElement("span");
      av.className = "se-avatar";
      av.style.backgroundColor = color;
      av.textContent = initials(displayName);
      chipBtn.appendChild(av);

      var nm = document.createElement("span");
      nm.textContent = displayName;
      chipBtn.appendChild(nm);

      if (isFollowing) {
        var pill = document.createElement("span");
        pill.className = "se-following-pill";
        pill.style.backgroundColor = color;
        pill.textContent = "Following";
        chipBtn.appendChild(pill);
      }

      chipBtn.addEventListener("click", function () {
        if (state.followingId === id) {
          state.followingId = null;
        } else {
          state.followingId = id;
          jumpToParticipant(id);
        }
        renderBar();
      });

      viewerList.appendChild(chipBtn);
    });
    renderFollowBanner();
  }

  function removeCursor(id) {
    var node = cursorNodes[id];
    if (node && node.parentNode) node.parentNode.removeChild(node);
    delete cursorNodes[id];
    delete state.remoteFocus[id];
    delete state.remoteViewports[id];
    delete state.remoteCursors[id];
  }

  function updateCursor(id, name, color, wx, wy) {
    if (id === sessionId) return;
    if (typeof wx !== "number" || typeof wy !== "number") return;
    var node = cursorNodes[id];
    if (!node) {
      node = document.createElement("div");
      node.className = "se-remote-cursor";
      var arrow = document.createElement("div");
      arrow.className = "se-cursor-arrow";
      var label = document.createElement("span");
      label.className = "se-cursor-label";
      node.appendChild(arrow);
      node.appendChild(label);
      cursorLayer.appendChild(node);
      cursorNodes[id] = node;
    }
    var safe = safeColor(color);
    node.style.color = safe;
    node.style.transform =
      "translate(" + Math.round(wx) + "px, " + Math.round(wy) + "px)";
    var labelEl = node.querySelector(".se-cursor-label");
    if (labelEl) {
      labelEl.style.backgroundColor = safe;
      labelEl.textContent = name || "Guest";
    }
  }

  function setParticipants(list) {
    var next = Object.create(null);
    if (Array.isArray(list)) {
      list.forEach(function (p) {
        if (p && p.session_id) next[p.session_id] = p;
      });
    }
    Object.keys(cursorNodes).forEach(function (id) {
      if (!next[id]) removeCursor(id);
    });
    Object.keys(state.remoteViewports).forEach(function (id) {
      if (!next[id]) delete state.remoteViewports[id];
    });
    Object.keys(state.remoteCursors).forEach(function (id) {
      if (!next[id]) delete state.remoteCursors[id];
    });
    Object.keys(state.remoteFocus).forEach(function (id) {
      if (!next[id]) delete state.remoteFocus[id];
    });
    if (state.followingId && !next[state.followingId]) state.followingId = null;
    state.participants = next;
    renderBar();
    updateSelectionHighlight();
  }

  function sendEvent(eventType, payload) {
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    try {
      socket.send(JSON.stringify({ event_type: eventType, payload: payload }));
    } catch (_e) {
      // ignore send errors
    }
  }

  // Pan & Zoom Interactions
  var dragging = false;
  var dragStartX = 0;
  var dragStartY = 0;
  var panStartX = 0;
  var panStartY = 0;

  viewport.addEventListener("pointerdown", function (ev) {
    if (ev.button !== 0) return;
    if (
      ev.target.closest(".se-node") ||
      ev.target.closest(".se-gantt-bar") ||
      ev.target.closest(".se-gantt-label") ||
      ev.target.closest(".se-canvas-controls")
    ) {
      return;
    }
    dragging = true;
    dragStartX = ev.clientX;
    dragStartY = ev.clientY;
    panStartX = state.panX;
    panStartY = state.panY;
    viewport.classList.add("se-panning");
    detachFollow();
  });

  window.addEventListener("pointermove", function (ev) {
    if (dragging) {
      state.panX = panStartX + (ev.clientX - dragStartX);
      state.panY = panStartY + (ev.clientY - dragStartY);
      applyTransform(true);
    }
    var now = Date.now();
    if (now - lastCursorSent >= 55) {
      var rect = viewport.getBoundingClientRect();
      if (
        ev.clientX >= rect.left &&
        ev.clientX <= rect.right &&
        ev.clientY >= rect.top &&
        ev.clientY <= rect.bottom
      ) {
        lastCursorSent = now;
        var wx = (ev.clientX - rect.left - state.panX) / state.zoom;
        var wy = (ev.clientY - rect.top - state.panY) / state.zoom;
        sendEvent("cursor", { x: wx, y: wy });
      }
    }
  });

  window.addEventListener("pointerup", function () {
    if (dragging) {
      dragging = false;
      viewport.classList.remove("se-panning");
    }
  });

  viewport.addEventListener(
    "wheel",
    function (ev) {
      ev.preventDefault();
      detachFollow();
      var rect = viewport.getBoundingClientRect();
      var dy = ev.deltaY;
      if (ev.deltaMode === 1) dy *= 16;
      else if (ev.deltaMode === 2) dy *= 400;
      var factor = Math.exp(-dy * 0.0018);
      factor = Math.max(0.75, Math.min(1.33, factor));
      var prevZoom = state.zoom;
      var nextZoom = Math.max(0.2, Math.min(2.2, prevZoom * factor));
      var mx = ev.clientX - rect.left;
      var my = ev.clientY - rect.top;
      state.panX = mx - ((mx - state.panX) / prevZoom) * nextZoom;
      state.panY = my - ((my - state.panY) / prevZoom) * nextZoom;
      state.zoom = nextZoom;
      applyTransform(true);
    },
    { passive: false }
  );

  // Controls
  function zoomAroundCenter(multiplier) {
    detachFollow();
    var rect = viewport.getBoundingClientRect();
    var cx = rect.width ? rect.width / 2 : 0;
    var cy = rect.height ? rect.height / 2 : 0;
    var prevZoom = state.zoom;
    var nextZoom = Math.max(0.2, Math.min(2.2, prevZoom * multiplier));
    state.panX = cx - ((cx - state.panX) / prevZoom) * nextZoom;
    state.panY = cy - ((cy - state.panY) / prevZoom) * nextZoom;
    state.zoom = nextZoom;
    applyTransform(true);
  }

  sidebarToggle.addEventListener("click", function () {
    setSidebarCollapsed(!state.sidebarCollapsed);
  });
  zoomInBtn.addEventListener("click", function () {
    zoomAroundCenter(1.15);
  });
  zoomOutBtn.addEventListener("click", function () {
    zoomAroundCenter(0.85);
  });
  zoomFitBtn.addEventListener("click", function () {
    detachFollow();
    fitToView();
  });
  searchInput.addEventListener("input", function () {
    state.search = searchInput.value;
    renderCanvas();
  });
  aspectSelect.addEventListener("change", function () {
    detachFollow();
    state.aspectFilter = aspectSelect.value;
    state.drillPath = [];
    renderCanvas();
    fitToView();
  });
  statusSelect.addEventListener("change", function () {
    state.statusFilter = statusSelect.value;
    renderCanvas();
    fitToView();
  });
  diagramSelect.addEventListener("change", function () {
    detachFollow();
    state.diagramType = diagramSelect.value;
    renderCanvas();
    fitToView();
  });
  window.addEventListener("keydown", function (ev) {
    if (ev.key === "/" && document.activeElement !== searchInput) {
      ev.preventDefault();
      searchInput.focus();
    } else if (ev.key === "Escape" && state.selectedId) {
      closeInspector(true);
    }
  });

  // WebSocket Room Connection
  function connectWs() {
    var wsProto = location.protocol === "https:" ? "wss:" : "ws:";
    var wsUrl =
      wsProto +
      "//" +
      location.host +
      "/ws/rooms/" +
      encodeURIComponent(snapshotId) +
      "?session_id=" +
      encodeURIComponent(sessionId);
    try {
      socket = new WebSocket(wsUrl);
    } catch (_e) {
      state.connected = false;
      state.readonlyReason = "Read-only";
      renderBar();
      return;
    }

    socket.addEventListener("open", function () {
      state.connected = true;
      renderBar();
    });

    socket.addEventListener("message", function (ev) {
      var msg;
      try {
        msg = JSON.parse(ev.data);
      } catch (_e) {
        return;
      }
      if (!msg || typeof msg !== "object") return;
      if (msg.type === "joined") {
        state.connected = true;
        setParticipants(msg.participants);
        sendViewportNow();
        if (state.selectedId) {
          sendEvent("focus", getCurrentFocusPayload());
        }
        return;
      }
      if (msg.type === "error") {
        if (msg.error === "room_full" || msg.error === "link_expired") {
          state.connected = false;
          state.readonlyReason = "Read-only";
          renderBar();
        }
        return;
      }
      if (msg.event_type === "presence" && msg.payload) {
        if (Array.isArray(msg.payload.participants)) {
          setParticipants(msg.payload.participants);
        }
        if (msg.payload.action === "leave" && msg.session_id) {
          removeCursor(msg.session_id);
          updateSelectionHighlight();
        } else if (
          msg.payload.action === "join" &&
          msg.session_id &&
          msg.session_id !== sessionId
        ) {
          sendViewportNow();
          if (state.selectedId) {
            sendEvent("focus", getCurrentFocusPayload());
          }
        }
        return;
      }
      if (msg.event_type === "cursor" && msg.payload) {
        if (
          msg.session_id &&
          msg.session_id !== sessionId &&
          typeof msg.payload.x === "number" &&
          typeof msg.payload.y === "number"
        ) {
          state.remoteCursors[msg.session_id] = {
            x: msg.payload.x,
            y: msg.payload.y,
          };
        }
        updateCursor(
          msg.session_id,
          msg.display_name,
          msg.color,
          msg.payload.x,
          msg.payload.y
        );
        return;
      }
      if (msg.event_type === "focus" && msg.payload) {
        if (msg.session_id === sessionId) return;
        if (!msg.payload.element_id || msg.payload.closed) {
          delete state.remoteFocus[msg.session_id];
          updateSelectionHighlight();
          if (state.followingId && msg.session_id === state.followingId) {
            closeInspector(false);
          }
          return;
        }
        state.remoteFocus[msg.session_id] = {
          element_id: msg.payload.element_id,
          display_name: msg.display_name,
          color: msg.color,
          scrollTop: msg.payload.scrollTop,
          scrollRatio: msg.payload.scrollRatio,
        };
        updateSelectionHighlight();
        if (state.followingId && msg.session_id === state.followingId) {
          if (state.selectedId === msg.payload.element_id) {
            applyInspectorScroll(msg.payload.scrollTop, msg.payload.scrollRatio);
          } else {
            pendingInspectorScroll = {
              element_id: msg.payload.element_id,
              scrollTop: msg.payload.scrollTop,
              scrollRatio: msg.payload.scrollRatio,
            };
            var hasViewport = Boolean(state.remoteViewports[msg.session_id]);
            if (hasViewport) {
              state.selectedId = msg.payload.element_id;
              updateSelectionHighlight();
              openInspector(msg.payload.element_id);
            } else {
              focusNode(msg.payload.element_id, false);
            }
          }
        }
        return;
      }
      if (msg.event_type === "viewport" && msg.payload) {
        if (msg.session_id && msg.session_id !== sessionId) {
          state.remoteViewports[msg.session_id] = {
            panX: msg.payload.panX,
            panY: msg.payload.panY,
            zoom: msg.payload.zoom,
            centerX: msg.payload.centerX,
            centerY: msg.payload.centerY,
            diagramType: msg.payload.diagramType,
            aspectFilter: msg.payload.aspectFilter,
            drillPath: msg.payload.drillPath,
          };
          if (state.followingId && msg.session_id === state.followingId) {
            applyRemoteViewport(state.remoteViewports[msg.session_id]);
          }
        }
      }
    });

    socket.addEventListener("close", function () {
      state.connected = false;
      state.followingId = null;
      if (!state.readonlyReason) state.readonlyReason = "Read-only";
      Object.keys(cursorNodes).forEach(removeCursor);
      renderBar();
    });
  }

  // Load Graph Data & Precompute Hierarchy Rollups
  fetch("/api/v1/snapshots/" + encodeURIComponent(snapshotId) + "/graph")
    .then(function (r) {
      return r.json();
    })
    .then(function (data) {
      if (!data || !data.ok) {
        brandMeta.textContent = "Failed to load snapshot graph";
        return;
      }
      state.meta = data.meta || {};
      state.aspects = data.aspects || [];
      state.aspectOrder = state.aspects.map(function (a) {
        return a.name;
      });
      state.aspectTitles = Object.create(null);
      state.aspects.forEach(function (a) {
        if (a && a.name && a.title) {
          state.aspectTitles[a.name] = a.title;
        }
      });
      state.nodes = data.nodes || [];
      state.edges = data.edges || [];

      state.nodes.forEach(function (n) {
        state.nodeById[n.id] = n;
      });
      state.nodes.forEach(function (n) {
        if (n.parent && state.nodeById[n.parent] && state.nodeById[n.parent].aspect === n.aspect) {
          if (!state.childrenByParent[n.parent]) state.childrenByParent[n.parent] = [];
          state.childrenByParent[n.parent].push(n.id);
        }
      });
      state.edges.forEach(function (e) {
        if (!state.outEdges[e.source]) state.outEdges[e.source] = [];
        state.outEdges[e.source].push(e);
        if (!state.inEdges[e.target]) state.inEdges[e.target] = [];
        state.inEdges[e.target].push(e);
        state.incidentCount[e.source] = (state.incidentCount[e.source] || 0) + 1;
        state.incidentCount[e.target] = (state.incidentCount[e.target] || 0) + 1;
      });

      var visiting = Object.create(null);
      function countDesc(id) {
        if (state.descCount[id] !== undefined) return state.descCount[id];
        if (visiting[id]) return 0;
        visiting[id] = true;
        var kids = state.childrenByParent[id];
        var sum = 0;
        if (kids) {
          for (var i = 0; i < kids.length; i++) {
            sum += 1 + countDesc(kids[i]);
          }
        }
        delete visiting[id];
        state.descCount[id] = sum;
        return sum;
      }
      state.nodes.forEach(function (n) {
        countDesc(n.id);
      });

      var repoLabel = (state.meta.repo_url || snapshotId)
        .replace(/^https?:\/\/(www\.)?/, "")
        .replace(/\/$/, "");
      brandTitle.textContent = repoLabel;
      brandMeta.textContent =
        state.nodes.length +
        " elements · " +
        state.edges.length +
        " links" +
        (state.meta.expires_at
          ? " · expires " + state.meta.expires_at.slice(0, 10)
          : "");

      aspectSelect.innerHTML = "";
      var allOpt = document.createElement("option");
      allOpt.value = "all";
      allOpt.textContent = "All aspects (" + state.nodes.length + ")";
      aspectSelect.appendChild(allOpt);
      state.aspects.forEach(function (a) {
        var opt = document.createElement("option");
        opt.value = a.name;
        opt.textContent = a.name + " (" + a.count + ")";
        aspectSelect.appendChild(opt);
      });

      renderCanvas();
      fitToView();
      connectWs();
    })
    .catch(function () {
      brandMeta.textContent = "Network error loading graph";
    });
})();
