/* ============================================================================
   FindIt API Client & Real-Time SSE Subscription Helper
   ============================================================================ */

const FindItAPI = (() => {
  const TOKEN_KEY = "findit_auth_token";
  let sseSource = null;

  function getToken() {
    return localStorage.getItem(TOKEN_KEY) || "";
  }

  function setToken(token) {
    if (token) {
      localStorage.setItem(TOKEN_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_KEY);
    }
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {});
    const token = getToken();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    const res = await fetch(path, { ...options, headers });
    let data = {};
    try {
      data = await res.json();
    } catch {
      data = {};
    }
    if (!res.ok) {
      const err = new Error(data.detail || `Request failed (${res.status})`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function connectEvents(onNotification, onStatus) {
    disconnectEvents();
    const token = getToken();
    if (!token) {
      if (onStatus) onStatus(false);
      return;
    }
    sseSource = new EventSource(`/api/events/stream?token=${encodeURIComponent(token)}`);
    sseSource.addEventListener("connected", () => {
      if (onStatus) onStatus(true);
    });
    sseSource.addEventListener("notification", (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (onNotification) onNotification(payload);
      } catch {}
    });
    sseSource.onerror = () => {
      if (onStatus) onStatus(false);
    };
  }

  function disconnectEvents() {
    if (sseSource) {
      sseSource.close();
      sseSource = null;
    }
  }

  return {
    getToken,
    setToken,
    connectEvents,
    disconnectEvents,
    getDemoUsers: () => request("/api/auth/demo-users"),
    me: () => request("/api/auth/me"),
    login: (email, password) =>
      request("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
    register: (full_name, email, password, department) =>
      request("/api/auth/register", {
        method: "POST",
        body: JSON.stringify({ full_name, email, password, department }),
      }),
    getZones: () => request("/api/zones"),
    listItems: (params = {}) => {
      const qs = new URLSearchParams();
      Object.entries(params).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== "" && v !== false) qs.set(k, String(v));
      });
      return request(`/api/items?${qs.toString()}`);
    },
    getItem: (id) => request(`/api/items/${id}`),
    createItem: (formData) => request("/api/items", { method: "POST", body: formData }),
    updateItemStatus: (id, status) =>
      request(`/api/items/${id}/status`, { method: "PATCH", body: JSON.stringify({ status }) }),
    search: (params = {}) => {
      const qs = new URLSearchParams();
      Object.entries(params).forEach(([k, v]) => {
        if (v !== undefined && v !== null && v !== "" && v !== false) qs.set(k, String(v));
      });
      return request(`/api/search?${qs.toString()}`);
    },
    searchByImage: (formData) => request("/api/search/image", { method: "POST", body: formData }),
    listMatches: () => request("/api/matches"),
    getMatch: (id) => request(`/api/matches/${id}`),
    dismissMatch: (id) => request(`/api/matches/${id}/dismiss`, { method: "POST" }),
    recomputeMatches: () => request("/api/matches/recompute", { method: "POST" }),
    listClaims: () => request("/api/claims"),
    submitClaim: (payload) =>
      request("/api/claims", { method: "POST", body: JSON.stringify(payload) }),
    resolveClaim: (id, payload) =>
      request(`/api/claims/${id}/resolve`, { method: "POST", body: JSON.stringify(payload) }),
    listNotifications: () => request("/api/notifications"),
    markAllRead: () => request("/api/notifications/read-all", { method: "POST" }),
    markOneRead: (id) => request(`/api/notifications/${id}/read`, { method: "POST" }),
    engineStats: () => request("/api/engine/stats"),
    engineCompare: (item_a_id, item_b_id) =>
      request("/api/engine/compare", {
        method: "POST",
        body: JSON.stringify({ item_a_id, item_b_id }),
      }),
    engineRerank: (weights) =>
      request("/api/engine/rerank", { method: "POST", body: JSON.stringify(weights) }),
  };
})();
