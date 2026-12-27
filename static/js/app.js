/* ============================================================================
   FindIt — Main Interactive Frontend Application
   ============================================================================ */

(() => {
  const state = {
    user: null,
    zones: [],
    categories: [],
    items: [],
    allItemsCache: [],
    matches: [],
    claims: [],
    notifications: [],
    unreadCount: 0,
    filters: {
      q: "",
      report_type: "",
      category: "",
      zone_id: "",
      has_photo: false,
    },
    isPhotoSearch: false,
    authMode: "login",
    pendingAuthAction: null,
    activeView: "browse",
  };

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function pct(val) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    return `${Math.round(val * 100)}%`;
  }

  function formatDate(iso) {
    if (!iso) return "";
    const d = new Date(iso.endsWith("Z") ? iso : `${iso}Z`);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function initials(name) {
    return (name || "?")
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((p) => p[0].toUpperCase())
      .join("");
  }

  function showToast(title, message, tone = "") {
    const stack = $("#toast-stack");
    const el = document.createElement("div");
    el.className = `toast ${tone}`;
    el.innerHTML = `<strong>${esc(title)}</strong>${message ? `<span>${esc(message)}</span>` : ""}`;
    stack.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 4200);
  }

  function openModal(id) {
    $(`#${id}`).classList.remove("hidden");
    document.body.style.overflow = "hidden";
  }

  function closeModal(id) {
    $(`#${id}`).classList.add("hidden");
    if ($$(".modal-backdrop:not(.hidden)").length === 0) {
      document.body.style.overflow = "";
    }
  }

  function barHtml(label, value, tone = "") {
    const w = value !== null && value !== undefined ? Math.max(0, Math.min(100, Math.round(value * 100))) : 0;
    const text = value !== null && value !== undefined ? `${w}%` : "N/A";
    return `
      <div class="metric-bar">
        <div class="metric-bar-head">
          <span>${esc(label)}</span>
          <strong>${text}</strong>
        </div>
        <div class="bar-track">
          <div class="bar-fill ${tone}" style="width: ${w}%"></div>
        </div>
      </div>
    `;
  }

  function renderPaletteSwatches(colors) {
    if (!colors || !colors.length) return "";
    return `<div class="palette-strip" title="Extracted dominant colors">${colors
      .map((c) => `<span class="swatch" style="background:${esc(c)}" title="${esc(c)}"></span>`)
      .join("")}</div>`;
  }

  /* ==================== Navigation ==================== */

  function switchView(view) {
    state.activeView = view;
    $$(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
    $("#notif-popover").classList.add("hidden");

    if (view === "matches") loadMatches();
    if (view === "claims") loadClaims();
    if (view === "engine") loadEngineLab();
  }

  /* ==================== Auth & Live SSE ==================== */

  function updateAccountUI() {
    const av = $("#account-avatar");
    const name = $("#account-name");
    const banner = $("#auth-current-banner");
    const logoutBtn = $("#btn-logout");

    if (state.user) {
      av.textContent = initials(state.user.full_name);
      av.style.background = state.user.avatar_color || "#1D4E45";
      av.style.color = "#ffffff";
      name.textContent = state.user.full_name.split(" ")[0];
      banner.classList.remove("hidden");
      banner.innerHTML = `<div><strong>${esc(state.user.full_name)}</strong> · ${esc(state.user.department)}${
        state.user.role === "staff" ? " (Staff)" : ""
      }</div>`;
      logoutBtn.classList.remove("hidden");
    } else {
      av.textContent = "?";
      av.style.background = "";
      av.style.color = "";
      name.textContent = "Sign in";
      banner.classList.add("hidden");
      logoutBtn.classList.add("hidden");
    }
  }

  async function initAuth() {
    if (FindItAPI.getToken()) {
      try {
        const res = await FindItAPI.me();
        state.user = res.user;
      } catch {
        FindItAPI.setToken("");
        state.user = null;
      }
    }
    updateAccountUI();
    connectLiveNotifications();
    loadDemoUsers();
  }

  function connectLiveNotifications() {
    const indicator = $("#sse-status");
    if (!state.user) {
      FindItAPI.disconnectEvents();
      indicator.textContent = "○ Offline";
      indicator.style.color = "var(--ink-muted)";
      state.notifications = [];
      state.unreadCount = 0;
      renderNotifications();
      return;
    }
    loadNotifications();
    FindItAPI.connectEvents(
      (evt) => {
        state.notifications.unshift(evt);
        state.unreadCount += 1;
        renderNotifications();
        showToast(evt.title, evt.message, evt.kind === "match_found" ? "success" : "alert");
        loadHeroStats();
        if (state.activeView === "matches") loadMatches();
        if (state.activeView === "claims") loadClaims();
      },
      (connected) => {
        indicator.textContent = connected ? "● Live" : "○ Connecting";
        indicator.style.color = connected ? "var(--found)" : "var(--amber)";
      }
    );
  }

  async function loadDemoUsers() {
    try {
      const { users } = await FindItAPI.getDemoUsers();
      $("#demo-users-list").innerHTML = users
        .map(
          (u) => `
          <button type="button" class="demo-user-card" data-demo-email="${esc(u.email)}">
            <span class="avatar-circle" style="background:${esc(u.avatar_color)};color:#fff">${esc(initials(u.full_name))}</span>
            <div>
              <strong>${esc(u.full_name)}</strong>
              <small>${esc(u.role === "staff" ? "Staff · " : "")}${esc(u.department)}</small>
            </div>
          </button>`
        )
        .join("");

      $$(".demo-user-card").forEach((btn) => {
        btn.addEventListener("click", async () => {
          try {
            const res = await FindItAPI.login(btn.dataset.demoEmail, "findit2026");
            finishAuth(res);
          } catch (err) {
            showToast("Sign-in failed", err.message);
          }
        });
      });
    } catch {}
  }

  function finishAuth(res) {
    FindItAPI.setToken(res.token);
    state.user = res.user;
    updateAccountUI();
    closeModal("modal-auth");
    connectLiveNotifications();
    loadItems();
    loadClaimsCount();
    showToast(`Signed in as ${res.user.full_name}`, res.user.department, "success");
    if (state.pendingAuthAction) {
      const fn = state.pendingAuthAction;
      state.pendingAuthAction = null;
      fn();
    }
  }

  function requireSignedIn(action) {
    if (state.user) {
      action();
    } else {
      state.pendingAuthAction = action;
      openModal("modal-auth");
    }
  }

  /* ==================== Notifications ==================== */

  async function loadNotifications() {
    if (!state.user) return;
    try {
      const res = await FindItAPI.listNotifications();
      state.notifications = res.notifications;
      state.unreadCount = res.unread_count;
      renderNotifications();
    } catch {}
  }

  function renderNotifications() {
    const badge = $("#notif-badge");
    if (state.unreadCount > 0) {
      badge.textContent = state.unreadCount > 9 ? "9+" : state.unreadCount;
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }

    const list = $("#notif-list");
    if (!state.user) {
      list.innerHTML = `<p class="empty-muted">Sign in to receive real-time match and verification alerts.</p>`;
      return;
    }
    if (!state.notifications.length) {
      list.innerHTML = `<p class="empty-muted">No notifications yet. New matches and claims appear here live.</p>`;
      return;
    }
    list.innerHTML = state.notifications
      .map(
        (n) => `
        <button class="notif-item ${n.is_read ? "" : "unread"}" data-notif-id="${n.id}" data-link-type="${esc(n.link_type)}" data-link-id="${n.link_id || ""}">
          <div class="notif-item-title">
            <span>${esc(n.title)}</span>
          </div>
          <div class="notif-item-msg">${esc(n.message)}</div>
          <div class="notif-item-time">${esc(formatDate(n.created_at))}</div>
        </button>`
      )
      .join("");

    $$(".notif-item").forEach((el) => {
      el.addEventListener("click", async () => {
        const nid = Number(el.dataset.notifId);
        try {
          await FindItAPI.markOneRead(nid);
          const item = state.notifications.find((x) => x.id === nid);
          if (item && !item.is_read) {
            item.is_read = 1;
            state.unreadCount = Math.max(0, state.unreadCount - 1);
            renderNotifications();
          }
        } catch {}
        $("#notif-popover").classList.add("hidden");
        const lt = el.dataset.linkType;
        const lid = Number(el.dataset.linkId);
        if (lt === "match" && lid) {
          openMatchModal(lid);
        } else if (lt === "claims") {
          switchView("claims");
        }
      });
    });
  }

  /* ==================== Metadata & Stats ==================== */

  async function loadZones() {
    const res = await FindItAPI.getZones();
    state.zones = res.zones;
    state.categories = res.categories;

    const catOpts = res.categories.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    $("#filter-category").innerHTML = `<option value="">All categories</option>${catOpts}`;
    $("#report-category").innerHTML = catOpts;

    const zoneOpts = res.zones
      .map((z) => `<option value="${z.id}">${esc(z.name)} (${esc(z.campus_area)})</option>`)
      .join("");
    $("#filter-zone").innerHTML = `<option value="">All locations</option>${zoneOpts}`;
    $("#report-zone").innerHTML = zoneOpts;
  }

  async function loadHeroStats() {
    try {
      const [stats, m] = await Promise.all([FindItAPI.engineStats(), FindItAPI.listMatches()]);
      $("#stat-open-lost").textContent = stats.metrics.open_lost;
      $("#stat-open-found").textContent = stats.metrics.open_found;
      $("#stat-matches").textContent = m.total;
      $("#nav-match-count").textContent = m.total;
    } catch {}
  }

  async function loadClaimsCount() {
    if (!state.user) {
      $("#nav-claim-count").classList.add("hidden");
      return;
    }
    try {
      const res = await FindItAPI.listClaims();
      const pending = res.claims.filter((c) => c.status === "pending").length;
      const badge = $("#nav-claim-count");
      if (pending > 0) {
        badge.textContent = pending;
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    } catch {}
  }

  /* ==================== Browse & Search ==================== */

  async function loadItems() {
    try {
      const hasQuery = Boolean(state.filters.q.trim());
      const res = hasQuery
        ? await FindItAPI.search(state.filters)
        : await FindItAPI.listItems(state.filters);

      state.items = res.items;
      if (!hasQuery && !state.filters.report_type && !state.filters.category && !state.filters.zone_id && !state.filters.has_photo) {
        state.allItemsCache = res.items;
      }

      const meta = $("#search-meta");
      const clearBtn = $("#btn-clear-search");
      if (hasQuery) {
        meta.classList.remove("hidden");
        clearBtn.classList.remove("hidden");
        $("#search-meta-text").textContent = `${res.total} result${res.total === 1 ? "" : "s"} via ${res.engine} for "${res.query}"`;
        $("#query-palette").innerHTML = "";
      } else if (!state.isPhotoSearch) {
        meta.classList.add("hidden");
        clearBtn.classList.toggle(
          "hidden",
          !(state.filters.report_type || state.filters.category || state.filters.zone_id || state.filters.has_photo)
        );
      }

      renderItemsGrid(state.items, false);
    } catch (err) {
      showToast("Could not load items", err.message);
    }
  }

  function renderItemsGrid(items, isVisual = false) {
    const grid = $("#items-grid");
    if (!items.length) {
      grid.innerHTML = `
        <div class="empty-state">
          <h3>No matching reports found</h3>
          <p>Try widening your search keywords or reporting a new lost or found item.</p>
        </div>
      `;
      return;
    }

    grid.innerHTML = items
      .map((item) => {
        const media = item.image_thumb_path || item.image_path
          ? `<img src="${esc(item.image_thumb_path || item.image_path)}" alt="${esc(item.title)}" loading="lazy" />`
          : `<div class="no-photo-frame">
               <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>
               <span>${esc(item.category)}</span>
               <small>Text &amp; zone report</small>
             </div>`;

        let rightChip = "";
        if (isVisual && item.visual_match) {
          rightChip = `<span class="match-chip">${pct(item.visual_match.image_score)} visual</span>`;
        } else if (item.top_match_score && item.status !== "returned") {
          rightChip = `<span class="match-chip">${pct(item.top_match_score)} match</span>`;
        } else if (item.status === "returned") {
          rightChip = `<span class="status-tag returned">Returned</span>`;
        } else if (item.status === "claimed") {
          rightChip = `<span class="status-tag claimed">Claim pending</span>`;
        }

        return `
          <article class="item-card" data-item-id="${item.id}" tabindex="0">
            <div class="card-media">
              ${media}
              <div class="card-badge-row">
                <span class="status-tag ${esc(item.report_type)}">${esc(item.report_type)}</span>
                ${rightChip}
              </div>
            </div>
            <div class="card-body">
              <div class="card-meta-top">
                <span>${esc(item.category)}</span>
                <span class="mono">${esc(item.ref_code)}</span>
              </div>
              <h3 class="card-title">${esc(item.title)}</h3>
              <p class="card-desc">${esc(item.description)}</p>
              <div class="card-foot">
                <span class="card-zone">
                  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>
                  ${esc(item.zone_name)}
                </span>
                ${renderPaletteSwatches(item.dominant_colors)}
              </div>
            </div>
          </article>
        `;
      })
      .join("");

    $$(".item-card").forEach((card) => {
      const open = () => openItemDetail(Number(card.dataset.itemId));
      card.addEventListener("click", open);
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          open();
        }
      });
    });
  }

  async function handlePhotoSearch(file) {
    if (!file) return;
    const fd = new FormData();
    fd.append("photo", file);
    if (state.filters.report_type) fd.append("report_type", state.filters.report_type);

    try {
      state.isPhotoSearch = true;
      const res = await FindItAPI.searchByImage(fd);
      $("#search-meta").classList.remove("hidden");
      $("#btn-clear-search").classList.remove("hidden");
      $("#search-meta-text").textContent = `Visual similarity search for "${file.name}" · Ranked ${res.total} photographed item${res.total === 1 ? "" : "s"} · pHash ${res.query_hashes.phash.slice(0, 8)}…`;
      $("#query-palette").innerHTML = `<span class="muted-inline">Detected palette:</span> ${renderPaletteSwatches(res.query_palette)}`;
      renderItemsGrid(res.items, true);
      showToast("Visual search complete", `Ranked ${res.total} items by color, edge & perceptual hash.`, "success");
    } catch (err) {
      showToast("Visual search failed", err.message);
    }
  }

  /* ==================== Item Detail Modal ==================== */

  async function openItemDetail(itemId) {
    try {
      const { item } = await FindItAPI.getItem(itemId);
      $("#detail-ref").textContent = item.ref_code;
      $("#detail-title").textContent = item.title;

      const mediaHtml = item.image_path
        ? `<img src="${esc(item.image_path)}" alt="${esc(item.title)}" />`
        : `<div class="no-photo-frame"><span>${esc(item.category)}</span><small>No photo attached</small></div>`;

      const secretHtml = item.secret_clue
        ? `<div class="claim-box secret">
             <span class="label-caps">Private Proof Clue (Only visible to you / staff)</span>
             <p>${esc(item.secret_clue)}</p>
           </div>`
        : "";

      const hashesHtml = item.visual_hashes
        ? `<div class="claim-box">
             <span class="label-caps">Extracted Visual Signature (${esc(item.visual_hashes.dimensions)})</span>
             <div class="hash-line"><span>pHash</span><span>${esc(item.visual_hashes.phash)}</span></div>
             <div class="hash-line"><span>dHash</span><span>${esc(item.visual_hashes.dhash)}</span></div>
             <div style="margin-top:6px;display:flex;align-items:center;gap:8px;font-size:0.78rem;color:var(--ink-muted)">
               <span>Dominant colors</span> ${renderPaletteSwatches(item.dominant_colors)}
             </div>
           </div>`
        : "";

      const matchesHtml = item.matches && item.matches.length
        ? `<div class="stack-sm">
             <span class="label-caps">Automatic Match Suggestions</span>
             ${item.matches
               .map(
                 (m) => `
                 <div class="rerank-row" style="cursor:pointer" data-open-match="${m.match_id}">
                   <div class="rerank-pair">
                     <span class="status-tag ${esc(m.other_item.report_type)}" style="margin-right:6px">${esc(m.other_item.report_type)}</span>
                     ${esc(m.other_item.title)} · <small style="color:var(--ink-muted)">${esc(m.other_item.zone_code)}</small>
                   </div>
                   <span class="rerank-score">${pct(m.total_score)} →</span>
                 </div>`
               )
               .join("")}
           </div>`
        : "";

      const isOwner = state.user && state.user.id === item.reporter_id;
      const canClaim = !isOwner && item.status !== "returned" && item.status !== "closed";

      $("#detail-body").innerHTML = `
        <div class="detail-grid">
          <div class="stack-sm">
            <div class="detail-photo">${mediaHtml}</div>
            ${hashesHtml}
          </div>
          <div class="detail-info">
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
              <span class="status-tag ${esc(item.report_type)}">${esc(item.report_type)}</span>
              <span class="status-tag ${esc(item.status)}">${esc(item.status)}</span>
              ${item.brand ? `<span class="ref-chip">${esc(item.brand)}</span>` : ""}
            </div>
            <p style="color:var(--ink-secondary);line-height:1.58">${esc(item.description)}</p>
            <div class="detail-meta-grid">
              <div class="detail-meta-item"><span>Location</span>${esc(item.zone_name)}</div>
              <div class="detail-meta-item"><span>Date</span>${esc(formatDate(item.event_date))}</div>
              <div class="detail-meta-item"><span>Specific spot</span>${esc(item.location_detail || "Not specified")}</div>
              <div class="detail-meta-item"><span>Pickup / Desk</span>${esc(item.desk_location)}</div>
            </div>
            <div class="claim-box">
              <span class="label-caps">Verification Prompt</span>
              <p>${esc(item.verification_prompt || "Share a unique identifying detail to prove ownership.")}</p>
            </div>
            ${secretHtml}
            ${
              canClaim
                ? `<button class="btn btn-primary" id="btn-detail-claim">
                     ${item.report_type === "found" ? "Claim &amp; Verify Ownership" : "I Found This Item"}
                   </button>`
                : ""
            }
          </div>
        </div>
        ${matchesHtml}
      `;

      const claimBtn = $("#btn-detail-claim");
      if (claimBtn) {
        claimBtn.addEventListener("click", () => {
          closeModal("modal-detail");
          openClaimModal(item.id, null, item.verification_prompt);
        });
      }
      $$("[data-open-match]", $("#detail-body")).forEach((el) => {
        el.addEventListener("click", () => {
          closeModal("modal-detail");
          openMatchModal(Number(el.dataset.openMatch));
        });
      });

      openModal("modal-detail");
    } catch (err) {
      showToast("Error loading item", err.message);
    }
  }

  /* ==================== Matches View & Inspector ==================== */

  async function loadMatches() {
    try {
      const res = await FindItAPI.listMatches();
      state.matches = res.matches;
      $("#nav-match-count").textContent = res.total;
      $("#stat-matches").textContent = res.total;

      const list = $("#matches-list");
      if (!res.matches.length) {
        list.innerHTML = `<div class="empty-state"><h3>No suggested matches yet</h3><p>When lost and found items share descriptions, images, or campus zones, FindIt pairs them here automatically.</p></div>`;
        return;
      }

      list.innerHTML = res.matches
        .map((m) => {
          const l = m.lost_item;
          const f = m.found_item;
          const thumb = (it) =>
            it.image_thumb_path
              ? `<img src="${esc(it.image_thumb_path)}" alt="${esc(it.title)}" />`
              : `<div class="match-thumb-empty">${esc(it.category)}</div>`;
          const scoreClass = m.total_score >= 0.72 ? "" : "medium";
          return `
            <article class="match-card">
              <div class="match-side">
                <div class="match-thumb">${thumb(l)}</div>
                <div class="match-side-info">
                  <div><span class="status-tag lost">Lost</span> <span class="mono" style="font-size:0.72rem;color:var(--ink-muted)">${esc(l.ref_code)}</span></div>
                  <div class="match-side-title">${esc(l.title)}</div>
                  <div class="match-side-meta">${esc(l.zone_name)} · ${esc(formatDate(l.event_date))}</div>
                </div>
              </div>

              <div class="match-center">
                <span class="score-pill ${scoreClass}">${pct(m.total_score)} match</span>
                <div class="match-subscores">
                  ${m.image_score !== null ? `img ${pct(m.image_score)} · ` : ""}txt ${pct(m.text_score)}
                </div>
                <div class="match-subscores">~${Math.round(m.distance_meters || 0)}m apart</div>
              </div>

              <div class="match-side">
                <div class="match-thumb">${thumb(f)}</div>
                <div class="match-side-info">
                  <div><span class="status-tag found">Found</span> <span class="mono" style="font-size:0.72rem;color:var(--ink-muted)">${esc(f.ref_code)}</span></div>
                  <div class="match-side-title">${esc(f.title)}</div>
                  <div class="match-side-meta">${esc(f.zone_name)} · ${esc(formatDate(f.event_date))}</div>
                </div>
              </div>

              <div class="match-footer">
                <p class="match-reason">${esc(m.explanation)}</p>
                <div style="display:flex;gap:8px;align-items:center">
                  ${
                    m.status === "claim_pending"
                      ? `<span class="status-tag pending">Claim pending</span>`
                      : m.status === "verified"
                      ? `<span class="status-tag approved">Verified</span>`
                      : ""
                  }
                  <button class="btn btn-secondary btn-sm" data-inspect-match="${m.id}">Inspect &amp; verify</button>
                </div>
              </div>
            </article>
          `;
        })
        .join("");

      $$("[data-inspect-match]").forEach((btn) => {
        btn.addEventListener("click", () => openMatchModal(Number(btn.dataset.inspectMatch)));
      });
    } catch (err) {
      showToast("Error loading matches", err.message);
    }
  }

  async function openMatchModal(matchId) {
    try {
      const { match: m } = await FindItAPI.getMatch(matchId);
      const l = m.lost_item;
      const f = m.found_item;
      const scoreEl = $("#match-modal-score");
      scoreEl.textContent = `${pct(m.total_score)} Confidence`;
      scoreEl.className = `score-pill ${m.total_score >= 0.72 ? "" : "medium"}`;

      const imgCard = (it, hashes) => `
        <div class="compare-img-box">
          ${
            it.image_path
              ? `<img src="${esc(it.image_path)}" alt="${esc(it.title)}" />`
              : `<div class="no-photo-frame" style="aspect-ratio:4/3"><span>${esc(it.category)}</span><small>No photo attached</small></div>`
          }
          <div class="compare-img-meta">
            <div style="display:flex;justify-content:space-between;align-items:center">
              <span class="status-tag ${esc(it.report_type)}">${esc(it.report_type)}</span>
              <span class="mono" style="font-size:0.74rem;color:var(--ink-muted)">${esc(it.ref_code)}</span>
            </div>
            <strong>${esc(it.title)}</strong>
            <small style="color:var(--ink-secondary)">${esc(it.zone_name)} · ${esc(formatDate(it.event_date))}</small>
            ${
              hashes
                ? `<div class="hash-line"><span>pHash ${esc(hashes.phash.slice(0, 12))}</span>${renderPaletteSwatches(it.dominant_colors)}</div>`
                : `<div class="hash-line"><span>Matched via text, zone &amp; time</span></div>`
            }
          </div>
        </div>
      `;

      const tokensHtml = (m.shared_tokens || []).length
        ? `<div class="token-list">${m.shared_tokens.map((t) => `<span class="token-tag">${esc(t)}</span>`).join("")}</div>`
        : "";

      const visSection = m.image_score !== null
        ? `<div class="claim-box">
             <span class="label-caps">Computer Vision Breakdown</span>
             <div class="bars-grid">
               ${barHtml("Overall Visual Score", m.image_score)}
               ${barHtml("Center-Weighted HSV Color", m.center_color_sim)}
               ${barHtml("Sobel Edge Texture", m.edge_sim, "navy")}
               ${barHtml("2D DCT pHash Similarity", m.phash_sim, "amber")}
               ${barHtml("dHash Gradient Similarity", m.dhash_sim, "amber")}
               ${barHtml("Global Color Histogram", m.color_sim, "muted")}
             </div>
           </div>`
        : `<div class="claim-box"><span class="label-caps">Visual Comparison</span><p style="font-size:0.85rem;color:var(--ink-secondary)">At least one item has no photo attached, so FindIt automatically rebalanced weights toward TF-IDF description, category, campus distance, and timing.</p></div>`;

      $("#match-modal-body").innerHTML = `
        <div class="compare-pair-grid">
          ${imgCard(l, m.lost_hashes)}
          ${imgCard(f, m.found_hashes)}
        </div>
        <div class="claim-box">
          <span class="label-caps">Hybrid Match Signals (~${Math.round(m.distance_meters || 0)}m apart)</span>
          <div class="bars-grid">
            ${barHtml("Text TF-IDF & Bigram Dice", m.text_score)}
            ${barHtml("Category Match", m.category_score)}
            ${barHtml("Spatial Proximity (Haversine)", m.location_score, "navy")}
            ${barHtml("Temporal Plausibility", m.time_score, "amber")}
          </div>
          ${tokensHtml}
        </div>
        ${visSection}
        <div class="modal-foot">
          <button type="button" class="btn btn-secondary" id="btn-match-dismiss">Not a match</button>
          <button type="button" class="btn btn-primary" id="btn-match-verify">Verify Ownership Privately</button>
        </div>
      `;

      $("#btn-match-dismiss").addEventListener("click", () => {
        requireSignedIn(async () => {
          try {
            await FindItAPI.dismissMatch(m.id);
            closeModal("modal-match");
            loadMatches();
            loadHeroStats();
            showToast("Suggestion dismissed", "Pair hidden from active match suggestions.");
          } catch (err) {
            showToast("Error", err.message);
          }
        });
      });

      $("#btn-match-verify").addEventListener("click", () => {
        closeModal("modal-match");
        openClaimModal(f.id, m.id, m.verification_prompt);
      });

      openModal("modal-match");
    } catch (err) {
      showToast("Error loading match", err.message);
    }
  }

  /* ==================== Private Ownership Claims ==================== */

  function openClaimModal(itemId, matchId, promptText) {
    requireSignedIn(() => {
      $("#claim-item-id").value = itemId;
      $("#claim-match-id").value = matchId || "";
      $("#claim-prompt-text").textContent =
        promptText || "Share a unique detail, card fragment, serial number, or hidden mark that proves ownership.";
      $("#claim-answer").value = "";
      $("#claim-contact").value = state.user ? state.user.email : "";
      openModal("modal-claim");
    });
  }

  async function loadClaims() {
    const list = $("#claims-list");
    if (!state.user) {
      list.innerHTML = `
        <div class="empty-state">
          <h3>Sign in to view private claims</h3>
          <p style="margin-bottom:14px">Ownership verification answers and contact details are kept private between the holder, claimant, and campus security.</p>
          <button class="btn btn-primary" id="btn-claims-signin">Sign in or try a demo account</button>
        </div>
      `;
      $("#btn-claims-signin").addEventListener("click", () => openModal("modal-auth"));
      return;
    }

    try {
      const res = await FindItAPI.listClaims();
      state.claims = res.claims;
      const pending = res.claims.filter((c) => c.status === "pending").length;
      const badge = $("#nav-claim-count");
      badge.textContent = pending;
      badge.classList.toggle("hidden", pending === 0);

      if (!res.claims.length) {
        list.innerHTML = `<div class="empty-state"><h3>No active claims for ${esc(state.user.full_name)}</h3><p>Submit a private ownership claim from any matched item, or switch to a demo account (like Nadia Qureshi · Staff) to review a pending claim.</p></div>`;
        return;
      }

      list.innerHTML = res.claims
        .map((c) => {
          const clueBlock = c.finder_secret_clue
            ? `<div class="claim-box secret">
                 <span class="label-caps">Your Private Clue (Hidden from claimant)</span>
                 <p>${esc(c.finder_secret_clue)}</p>
               </div>`
            : "";

          const actionBar =
            c.is_reviewer && c.status === "pending"
              ? `<div class="claim-actions">
                   <button class="btn btn-primary btn-sm" data-resolve-id="${c.id}" data-decision="approved">Approve &amp; Share Handoff</button>
                   <button class="btn btn-secondary btn-sm" data-resolve-id="${c.id}" data-decision="returned">Approve &amp; Mark Returned</button>
                   <button class="btn btn-danger btn-sm" data-resolve-id="${c.id}" data-decision="rejected">Request More Detail</button>
                 </div>`
              : c.is_reviewer && c.status === "approved"
              ? `<div class="claim-actions">
                   <span style="font-size:0.84rem;color:var(--found);font-weight:600">Approved — awaiting pickup at ${esc(c.handoff_location)}</span>
                   <button class="btn btn-primary btn-sm" data-resolve-id="${c.id}" data-decision="returned">Mark Returned</button>
                 </div>`
              : "";

          return `
            <article class="claim-card">
              <div class="claim-head">
                <div class="claim-item-row">
                  <div class="match-thumb" style="width:74px;height:58px">
                    ${
                      c.image_thumb_path
                        ? `<img src="${esc(c.image_thumb_path)}" alt="${esc(c.item_title)}" />`
                        : `<div class="match-thumb-empty">Item</div>`
                    }
                  </div>
                  <div>
                    <div style="display:flex;gap:8px;align-items:center">
                      <span class="mono" style="font-size:0.75rem;color:var(--ink-muted)">${esc(c.item_ref)}</span>
                      <span class="status-tag ${esc(c.status)}">${esc(c.status)}</span>
                    </div>
                    <strong style="font-size:1rem">${esc(c.item_title)}</strong>
                    <div style="font-size:0.8rem;color:var(--ink-muted)">
                      Claimant: ${esc(c.claimant_name)} · Holder: ${esc(c.finder_name)} · Desk: ${esc(c.desk_location)}
                    </div>
                  </div>
                </div>
                <span class="mono" style="font-size:0.74rem;color:var(--ink-muted)">${esc(formatDate(c.created_at))}</span>
              </div>

              <div class="claim-grid">
                <div class="claim-box">
                  <span class="label-caps">Challenge Prompt</span>
                  <p style="font-size:0.88rem">${esc(c.challenge_question)}</p>
                </div>
                <div class="claim-box">
                  <span class="label-caps">Private Verification Answer</span>
                  <p style="font-size:0.88rem">${esc(c.claimant_answer)}</p>
                  <div style="margin-top:6px;font-size:0.77rem;color:var(--ink-muted)">Contact: ${esc(c.private_contact)}</div>
                </div>
                ${clueBlock}
              </div>
              ${actionBar}
            </article>
          `;
        })
        .join("");

      $$("[data-resolve-id]").forEach((btn) => {
        btn.addEventListener("click", async () => {
          const cid = Number(btn.dataset.resolveId);
          const decision = btn.dataset.decision;
          try {
            await FindItAPI.resolveClaim(cid, {
              decision,
              reviewer_note: decision === "rejected" ? "Please provide an additional identifying detail." : "Ownership confirmed.",
            });
            showToast("Claim updated", `Marked as ${decision}. Claimant notified live.`, "success");
            loadClaims();
            loadHeroStats();
          } catch (err) {
            showToast("Could not update claim", err.message);
          }
        });
      });
    } catch (err) {
      showToast("Error loading claims", err.message);
    }
  }

  /* ==================== Engine Lab ==================== */

  async function loadEngineLab() {
    try {
      if (!state.allItemsCache.length) {
        const all = await FindItAPI.listItems();
        state.allItemsCache = all.items;
      }

      const opts = state.allItemsCache
        .map((it) => `<option value="${it.id}">[${esc(it.report_type.toUpperCase())}] ${esc(it.ref_code)} — ${esc(it.title)}</option>`)
        .join("");
      const selA = $("#lab-item-a");
      const selB = $("#lab-item-b");
      if (!selA.options.length) {
        selA.innerHTML = opts;
        selB.innerHTML = opts;
        // Preselect the cognac leather wallet lost/found photo pair
        const walletL = state.allItemsCache.find((i) => i.ref_code === "FI-L101");
        const walletF = state.allItemsCache.find((i) => i.ref_code === "FI-F201");
        if (walletL && walletF) {
          selA.value = walletL.id;
          selB.value = walletF.id;
        } else if (state.allItemsCache.length >= 2) {
          selB.selectedIndex = 1;
        }
      }

      const stats = await FindItAPI.engineStats();
      $("#engine-db-name").textContent = `${stats.schema.engine} · ${stats.schema.db_size_kb} KB`;
      $("#engine-schema-stats").innerHTML = Object.entries(stats.schema.table_counts)
        .map(
          ([table, count]) => `
          <div class="schema-tile">
            <strong>${count}</strong>
            <span>${esc(table)}</span>
          </div>`
        )
        .join("");

      $("#engine-algo-notes").innerHTML = `
        <div class="algo-group">
          <span class="label-caps">Image Similarity Pipeline</span>
          <ul>${stats.algorithms.image.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        </div>
        <div class="algo-group">
          <span class="label-caps">Search &amp; Matching</span>
          <ul>${stats.algorithms.search.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        </div>
        <div class="algo-group">
          <span class="label-caps">Privacy &amp; Security</span>
          <ul>${stats.algorithms.privacy.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>
        </div>
      `;

      runLabCompare();
      runRerank();
    } catch (err) {
      showToast("Engine Lab error", err.message);
    }
  }

  async function runLabCompare() {
    const a = Number($("#lab-item-a").value);
    const b = Number($("#lab-item-b").value);
    if (!a || !b) return;
    try {
      const { item_a, item_b, comparison: c } = await FindItAPI.engineCompare(a, b);
      const vis = c.visual_detail;
      const box = (it) => `
        <div class="compare-img-box">
          ${it.thumb ? `<img src="${esc(it.thumb)}" alt="${esc(it.title)}" />` : `<div class="no-photo-frame" style="aspect-ratio:4/3"><span>No photo</span></div>`}
          <div class="compare-img-meta">
            <strong>${esc(it.title)}</strong>
            ${it.phash ? `<div class="hash-line"><span>pHash ${esc(it.phash)}</span></div>` : ""}
            ${it.dhash ? `<div class="hash-line"><span>dHash ${esc(it.dhash)}</span></div>` : ""}
            ${renderPaletteSwatches(it.dominant_colors)}
          </div>
        </div>
      `;
      $("#lab-compare-result").innerHTML = `
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:14px;flex-wrap:wrap;gap:10px">
          <div>
            <strong>Composite Score: ${pct(c.total_score)}</strong>
            <span class="muted-inline" style="margin-left:8px">${esc(c.explanation)}</span>
          </div>
          ${
            vis
              ? `<span class="mono" style="font-size:0.75rem;color:var(--ink-secondary)">Hamming pHash=${vis.hamming_phash}/64 · dHash=${vis.hamming_dhash}/64</span>`
              : ""
          }
        </div>
        <div class="compare-pair-grid">
          ${box(item_a)}
          ${box(item_b)}
        </div>
        <div class="bars-grid">
          ${vis ? barHtml("Image Similarity (Composite)", vis.image_score) : ""}
          ${vis ? barHtml("Gaussian Center HSV Color", vis.center_color_sim) : ""}
          ${vis ? barHtml("Dominant Palette Similarity", vis.palette_sim, "amber") : ""}
          ${vis ? barHtml("Sobel Edge Descriptor", vis.edge_sim, "navy") : ""}
          ${barHtml("TF-IDF + Bigram Text Score", c.text_score)}
          ${barHtml("Spatial Proximity (Haversine)", c.location_score, "navy")}
          ${barHtml("Timeline Plausibility", c.time_score, "amber")}
          ${barHtml("Category Compatibility", c.category_score, "muted")}
        </div>
      `;
    } catch (err) {
      showToast("Compare failed", err.message);
    }
  }

  let rerankTimer = null;
  function runRerank() {
    clearTimeout(rerankTimer);
    rerankTimer = setTimeout(async () => {
      const weights = {
        image: Number($("#w-image").value),
        text: Number($("#w-text").value),
        category: Number($("#w-category").value),
        location: Number($("#w-location").value),
        time: Number($("#w-time").value),
      };
      const sum = Object.values(weights).reduce((a, b) => a + b, 0) || 1;
      $("#lbl-w-image").textContent = `${Math.round((weights.image / sum) * 100)}%`;
      $("#lbl-w-text").textContent = `${Math.round((weights.text / sum) * 100)}%`;
      $("#lbl-w-category").textContent = `${Math.round((weights.category / sum) * 100)}%`;
      $("#lbl-w-location").textContent = `${Math.round((weights.location / sum) * 100)}%`;
      $("#lbl-w-time").textContent = `${Math.round((weights.time / sum) * 100)}%`;

      try {
        const res = await FindItAPI.engineRerank(weights);
        $("#rerank-results").innerHTML = res.pairs
          .slice(0, 6)
          .map(
            (p, idx) => `
            <div class="rerank-row">
              <div class="rerank-pair"><span class="mono" style="color:var(--ink-muted);margin-right:6px">#${idx + 1}</span>${esc(p.lost_title)} ↔ ${esc(p.found_title)}</div>
              <span class="rerank-score">${pct(p.total_score)}</span>
            </div>`
          )
          .join("");
      } catch {}
    }, 120);
  }

  /* ==================== Event Bindings ==================== */

  function bindEvents() {
    // Nav tabs
    $$(".nav-tab").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
    $("#brand-logo").addEventListener("click", (e) => {
      e.preventDefault();
      switchView("browse");
    });

    // Modal close buttons & backdrop click
    $$("[data-close]").forEach((btn) => btn.addEventListener("click", () => closeModal(btn.dataset.close)));
    $$(".modal-backdrop").forEach((bd) => {
      bd.addEventListener("click", (e) => {
        if (e.target === bd) closeModal(bd.id);
      });
    });

    // Report modal
    $("#btn-open-report").addEventListener("click", () => {
      requireSignedIn(() => {
        const now = new Date();
        now.setMinutes(now.getMinutes() - now.getTimezoneOffset());
        $("#report-date").value = now.toISOString().slice(0, 16);
        openModal("modal-report");
      });
    });

    // Drag-and-drop photo uploader
    const uploadZone = $("#upload-zone");
    const fileInput = $("#report-photo");
    const setPreview = (file) => {
      if (!file) {
        $("#upload-placeholder").classList.remove("hidden");
        $("#upload-preview-wrap").classList.add("hidden");
        fileInput.value = "";
        return;
      }
      const reader = new FileReader();
      reader.onload = (e) => {
        $("#upload-preview-img").src = e.target.result;
        $("#upload-placeholder").classList.add("hidden");
        $("#upload-preview-wrap").classList.remove("hidden");
      };
      reader.readAsDataURL(file);
    };

    uploadZone.addEventListener("click", (e) => {
      if (e.target.closest("#btn-remove-photo")) return;
      fileInput.click();
    });
    fileInput.addEventListener("change", () => setPreview(fileInput.files[0]));
    $("#btn-remove-photo").addEventListener("click", () => setPreview(null));
    ["dragenter", "dragover"].forEach((ev) =>
      uploadZone.addEventListener(ev, (e) => {
        e.preventDefault();
        uploadZone.classList.add("dragover");
      })
    );
    ["dragleave", "drop"].forEach((ev) =>
      uploadZone.addEventListener(ev, (e) => {
        e.preventDefault();
        uploadZone.classList.remove("dragover");
      })
    );
    uploadZone.addEventListener("drop", (e) => {
      const f = e.dataTransfer.files[0];
      if (f) {
        const dt = new DataTransfer();
        dt.items.add(f);
        fileInput.files = dt.files;
        setPreview(f);
      }
    });

    // Submit report
    $("#report-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = $("#btn-submit-report");
      btn.disabled = true;
      btn.textContent = "Analyzing & publishing…";
      try {
        const fd = new FormData(e.target);
        if (fileInput.files[0]) {
          fd.set("photo", fileInput.files[0]);
        } else {
          fd.delete("photo");
        }
        const res = await FindItAPI.createItem(fd);
        e.target.reset();
        setPreview(null);
        closeModal("modal-report");
        await Promise.all([loadItems(), loadHeroStats()]);
        if (res.matches_discovered > 0) {
          showToast(
            `Published ${res.ref_code} · ${res.matches_discovered} match${res.matches_discovered > 1 ? "es" : ""} found!`,
            `Top score: ${pct(res.top_matches[0].total_score)}. Check the Matches tab.`,
            "success"
          );
        } else {
          showToast(`Published ${res.ref_code}`, "FindIt will notify you automatically when a matching report arrives.", "success");
        }
      } catch (err) {
        showToast("Could not publish report", err.message);
      } finally {
        btn.disabled = false;
        btn.textContent = "Publish & Find Matches";
      }
    });

    // Search & filters
    $("#search-form").addEventListener("submit", (e) => {
      e.preventDefault();
      state.isPhotoSearch = false;
      state.filters.q = $("#search-input").value;
      loadItems();
    });
    $("#photo-search-input").addEventListener("change", (e) => {
      if (e.target.files[0]) handlePhotoSearch(e.target.files[0]);
      e.target.value = "";
    });
    $$(".seg-btn[data-type]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $$(".seg-btn[data-type]").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        state.filters.report_type = btn.dataset.type;
        state.isPhotoSearch = false;
        loadItems();
      });
    });
    $("#filter-category").addEventListener("change", (e) => {
      state.filters.category = e.target.value;
      state.isPhotoSearch = false;
      loadItems();
    });
    $("#filter-zone").addEventListener("change", (e) => {
      state.filters.zone_id = e.target.value;
      state.isPhotoSearch = false;
      loadItems();
    });
    $("#filter-has-photo").addEventListener("change", (e) => {
      state.filters.has_photo = e.target.checked;
      state.isPhotoSearch = false;
      loadItems();
    });
    $("#btn-clear-search").addEventListener("click", () => {
      state.filters = { q: "", report_type: "", category: "", zone_id: "", has_photo: false };
      state.isPhotoSearch = false;
      $("#search-input").value = "";
      $("#filter-category").value = "";
      $("#filter-zone").value = "";
      $("#filter-has-photo").checked = false;
      $$(".seg-btn[data-type]").forEach((b) => b.classList.toggle("active", b.dataset.type === ""));
      $("#search-meta").classList.add("hidden");
      $("#btn-clear-search").classList.add("hidden");
      loadItems();
    });

    // Recompute matches
    $("#btn-recompute").addEventListener("click", async () => {
      const res = await FindItAPI.recomputeMatches();
      await loadMatches();
      showToast("Matcher finished", `Checked all pairs (${res.new_matches} new match${res.new_matches === 1 ? "" : "es"}).`, "success");
    });

    // Private claim submit
    $("#claim-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await FindItAPI.submitClaim({
          item_id: Number($("#claim-item-id").value),
          match_id: $("#claim-match-id").value ? Number($("#claim-match-id").value) : null,
          claimant_answer: $("#claim-answer").value,
          private_contact: $("#claim-contact").value,
        });
        closeModal("modal-claim");
        showToast("Private claim sent", "The item holder was notified to verify your answer.", "success");
        loadClaimsCount();
        switchView("claims");
      } catch (err) {
        showToast("Could not submit claim", err.message);
      }
    });

    // Notifications popover
    $("#btn-notif").addEventListener("click", (e) => {
      e.stopPropagation();
      $("#notif-popover").classList.toggle("hidden");
    });
    document.addEventListener("click", (e) => {
      if (!e.target.closest(".notif-wrap")) {
        $("#notif-popover").classList.add("hidden");
      }
    });
    $("#btn-mark-all-read").addEventListener("click", async () => {
      if (!state.user) return;
      await FindItAPI.markAllRead();
      state.notifications.forEach((n) => (n.is_read = 1));
      state.unreadCount = 0;
      renderNotifications();
    });

    // Account modal & auth
    $("#btn-account").addEventListener("click", () => openModal("modal-auth"));
    $("#auth-tab-login").addEventListener("click", () => {
      state.authMode = "login";
      $("#auth-tab-login").classList.add("active");
      $("#auth-tab-register").classList.remove("active");
      $("#auth-name-wrap").classList.add("hidden");
      $("#auth-dept-wrap").classList.add("hidden");
      $("#btn-auth-submit").textContent = "Sign in";
    });
    $("#auth-tab-register").addEventListener("click", () => {
      state.authMode = "register";
      $("#auth-tab-register").classList.add("active");
      $("#auth-tab-login").classList.remove("active");
      $("#auth-name-wrap").classList.remove("hidden");
      $("#auth-dept-wrap").classList.remove("hidden");
      $("#btn-auth-submit").textContent = "Create account";
    });
    $("#auth-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = $("#auth-error");
      errEl.classList.add("hidden");
      try {
        const email = $("#auth-email").value;
        const pw = $("#auth-password").value;
        const res =
          state.authMode === "register"
            ? await FindItAPI.register($("#auth-full-name").value, email, pw, $("#auth-dept").value)
            : await FindItAPI.login(email, pw);
        finishAuth(res);
      } catch (err) {
        errEl.textContent = err.message;
        errEl.classList.remove("hidden");
      }
    });
    $("#btn-logout").addEventListener("click", () => {
      FindItAPI.setToken("");
      state.user = null;
      updateAccountUI();
      connectLiveNotifications();
      loadClaimsCount();
      loadItems();
      closeModal("modal-auth");
      showToast("Signed out", "Private details are now hidden.");
    });

    // Engine Lab controls
    $("#btn-lab-compare").addEventListener("click", runLabCompare);
    ["w-image", "w-text", "w-category", "w-location", "w-time"].forEach((id) => {
      $(`#${id}`).addEventListener("input", runRerank);
    });
    $("#btn-reset-weights").addEventListener("click", () => {
      $("#w-image").value = 36;
      $("#w-text").value = 30;
      $("#w-category").value = 16;
      $("#w-location").value = 10;
      $("#w-time").value = 8;
      runRerank();
    });
  }

  /* ==================== Bootstrap ==================== */

  async function init() {
    bindEvents();
    await loadZones();
    await initAuth();
    await Promise.all([loadItems(), loadHeroStats(), loadClaimsCount()]);
  }

  init();
})();
