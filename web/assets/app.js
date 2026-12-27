/* «Поток» — клиентское приложение электронной очереди (без зависимостей). */
(() => {
  "use strict";

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmtTime = (iso) => (iso ? new Date(iso).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" }) : "—");

  const state = {
    view: "terminal",
    ticketId: Number(localStorage.getItem("potok_ticket_id")) || null,
    ticket: null,
    operatorUser: null,
    adminUser: null,
    boardTimer: null,
    operatorTimer: null,
  };

  async function api(path, { method = "GET", body } = {}) {
    const res = await fetch(path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json" } : {},
      body: body !== undefined ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
    });
    let data = null;
    try { data = await res.json(); } catch { /* ignore */ }
    if (!res.ok) {
      const err = new Error((data && data.error && data.error.message) || `Ошибка ${res.status}`);
      err.code = data && data.error && data.error.code;
      err.status = res.status;
      throw err;
    }
    return data;
  }

  let toastTimer = null;
  function toast(message) {
    const el = $("#toast");
    el.textContent = message;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 3200);
  }

  function switchView(view) {
    state.view = view;
    $$(".pill").forEach((p) => p.classList.toggle("is-active", p.dataset.view === view));
    $$(".view").forEach((v) => v.classList.toggle("is-active", v.id === `view-${view}`));
    if (view === "terminal") { loadServices(); refreshMyTicket(); }
    if (view === "board") { refreshBoard(); startBoardTimer(); } else stopBoardTimer();
    if (view === "operator") { initOperator(); }
    if (view === "admin") { initAdmin(); }
    if (view !== "operator") stopOperatorTimer();
  }

  // ------------------------------------------------------------- Терминал
  let servicesCache = [];
  async function loadServices() {
    try {
      const data = await api("/api/services");
      servicesCache = data.services;
      const box = $("#service-list");
      box.innerHTML = data.services.map((s) => `
        <button class="service-btn" data-service="${s.id}" role="listitem">
          <span class="s-prefix">${esc(s.prefix)}</span>
          <span><span class="s-name">${esc(s.name)}</span><span class="s-desc">${esc(s.description)}</span></span>
          <span class="s-time">≈ ${esc(s.avg_minutes)} мин</span>
        </button>`).join("");
      $$(".service-btn", box).forEach((b) => b.addEventListener("click", () => issueTicket(Number(b.dataset.service))));
    } catch (e) {
      toast("Не удалось загрузить список услуг: " + e.message);
    }
  }

  async function issueTicket(serviceId) {
    try {
      const data = await api("/api/tickets", { method: "POST", body: { service_id: serviceId } });
      state.ticketId = data.ticket.id;
      state.ticket = data.ticket;
      localStorage.setItem("potok_ticket_id", String(data.ticket.id));
      renderTicket();
      toast(`Талон ${data.ticket.number} получен`);
    } catch (e) {
      toast(e.message);
    }
  }

  async function refreshMyTicket() {
    if (!state.ticketId) { renderTicket(); return; }
    try {
      const data = await api(`/api/tickets/${state.ticketId}`);
      state.ticket = data.ticket;
      renderTicket();
    } catch (e) {
      if (e.status === 404) { clearTicket(); } else { toast(e.message); }
    }
  }

  function clearTicket() {
    state.ticketId = null; state.ticket = null;
    localStorage.removeItem("potok_ticket_id");
    renderTicket();
  }

  function renderTicket() {
    const card = $("#ticket-card");
    const t = state.ticket;
    if (!t) {
      card.innerHTML = `<div class="ticket-empty"><div class="ticket-empty-icon">🎫</div>
        <h2>Ваш талон появится здесь</h2>
        <p>Выберите услугу слева, чтобы получить номер и занять место в очереди.</p></div>`;
      return;
    }
    const statusLabel = { waiting: "Ожидает вызова", called: "Вас вызывают", in_service: "На обслуживании", served: "Обслужен", skipped: "Не явился", cancelled: "Отменён" }[t.status] || t.status;
    const windowBlock = t.window_number ? `<p class="t-priority">Подойдите к окну № ${esc(t.window_number)}</p>` : "";
    const canCancel = t.status === "waiting";
    card.innerHTML = `<div class="ticket-real">
      <div class="t-label">Ваш талон</div>
      <div class="t-number">${esc(t.number)}</div>
      <div class="t-service">${esc(t.service_name)}</div>
      ${windowBlock}
      <div class="ticket-stats">
        <div><strong>${t.position ?? "—"}</strong><small>${t.status === "waiting" ? "место в очереди" : "статус"}</small></div>
        <div><strong>${t.estimated_wait_minutes ?? 0} мин</strong><small>оценка ожидания</small></div>
      </div>
      <p class="hint" style="margin-top:14px">Статус: ${esc(statusLabel)}</p>
      ${canCancel ? '<button class="btn danger" id="cancel-ticket-btn">Отменить талон</button>' : ""}
    </div>`;
    const cancelBtn = $("#cancel-ticket-btn");
    if (cancelBtn) cancelBtn.addEventListener("click", cancelMyTicket);
  }

  async function cancelMyTicket() {
    if (!state.ticketId) return;
    try {
      await api(`/api/tickets/${state.ticketId}/cancel`, { method: "POST" });
      toast("Талон отменён");
      clearTicket();
    } catch (e) { toast(e.message); }
  }

  // --------------------------------------------------------------- Табло
  function startBoardTimer() {
    stopBoardTimer();
    state.boardTimer = setInterval(() => { if (state.view === "board") refreshBoard(); }, 4000);
  }
  function stopBoardTimer() { clearInterval(state.boardTimer); state.boardTimer = null; }

  async function refreshBoard() {
    try {
      const data = await api("/api/board");
      $("#board-waiting").textContent = data.waiting_count;
      $("#board-windows").textContent = data.windows.length;
      const grid = $("#board-windows-grid");
      grid.innerHTML = data.windows.map((w) => {
        const cur = w.current;
        const busy = cur && cur.status === "in_service";
        return `<article class="window-card">
          <div class="w-head"><span class="w-title">Окно № ${esc(w.number)}</span><span class="w-services">${w.services.map((s) => esc(s.prefix)).join(" · ")}</span></div>
          <div class="w-number ${cur ? "" : "idle"}">${cur ? esc(cur.number) : "свободно"}</div>
          <div class="w-status ${busy ? "service" : ""}">${busy ? "Обслуживание" : cur ? "Вызван" : "Ожидает посетителя"}</div>
        </article>`;
      }).join("");

      const waitBox = $("#board-waiting-list");
      waitBox.innerHTML = data.waiting.length ? data.waiting.map((t, i) => `
        <div class="queue-item"><span class="q-number">${esc(t.number)}</span>
          <span class="q-name">${esc(t.service_name)}</span>
          ${t.priority ? '<span class="q-badge">приоритет</span>' : `<span class="q-badge" style="background:#e9f1f0;color:#0b5c56">№ ${i + 1}</span>`}
        </div>`).join("") : '<div class="queue-empty">Ожидающих нет — все посетители обслужены.</div>';

      const recBox = $("#board-recent-list");
      recBox.innerHTML = data.recent.length ? data.recent.map((t) => `
        <div class="queue-item"><span class="q-number">${esc(t.number)}</span>
          <span class="q-name">${esc(t.service_name)}</span>
          <span class="q-badge" style="background:var(--brand-soft);color:var(--brand-dark)">${t.status === "served" ? "обслужен" : "не явился"} · ${fmtTime(t.finished_at)}</span>
        </div>`).join("") : '<div class="queue-empty">Пока никто не обслужен.</div>';
    } catch (e) { /* табло тихо игнорирует временные ошибки */ }
  }

  // ------------------------------------------------------------ Оператор
  async function initOperator() {
    try {
      const data = await api("/api/auth/me");
      if (data.user && ["operator", "admin"].includes(data.user.role) && data.user.window_id) {
        state.operatorUser = data.user;
        showOperatorWorkspace();
        return;
      }
    } catch { /* не авторизован */ }
    state.operatorUser = null;
    $("#operator-login").hidden = false;
    $("#operator-workspace").hidden = true;
    $("#operator-logout-btn").hidden = true;
  }

  function showOperatorWorkspace() {
    $("#operator-login").hidden = true;
    $("#operator-workspace").hidden = false;
    $("#operator-logout-btn").hidden = false;
    refreshOperator();
    stopOperatorTimer();
    state.operatorTimer = setInterval(() => { if (state.view === "operator") refreshOperator(); }, 5000);
  }
  function stopOperatorTimer() { clearInterval(state.operatorTimer); state.operatorTimer = null; }

  async function refreshOperator() {
    try {
      const data = await api("/api/operator/window");
      state.operatorUser = data.user;
      const cur = data.current;
      const curBox = $("#operator-current");
      if (cur) {
        const canStart = cur.status === "called";
        curBox.innerHTML = `<div class="c-label">Текущий посетитель</div>
          <div class="c-number">${esc(cur.number)}</div>
          <div class="c-service">${esc(cur.service_name)} · ${cur.status === "called" ? "вызван" : "на обслуживании"}</div>
          <div class="c-actions">
            ${canStart ? '<button class="btn primary" id="op-start">Начать обслуживание</button>' : '<button class="btn primary" id="op-complete">Завершить обслуживание</button>'}
            <button class="btn danger" id="op-skip">Не явился</button>
          </div>
          ${canStart ? "" : '<input class="c-note" id="op-note" placeholder="Комментарий к обслуживанию (необязательно)">'}`;
        if (canStart) $("#op-start").addEventListener("click", () => operatorAction(cur.id, "start"));
        else $("#op-complete").addEventListener("click", () => operatorAction(cur.id, "complete", { note: $("#op-note").value }));
        $("#op-skip").addEventListener("click", () => operatorAction(cur.id, "skip"));
      } else {
        curBox.innerHTML = `<div class="c-label">Текущий посетитель</div>
          <div class="c-number" style="color:#b7c9c7;font-size:1.6rem">Нет вызова</div>
          <p class="muted" style="margin-top:12px">Когда окно свободно, нажмите «Вызвать следующего».</p>`;
      }

      const select = $("#operator-service-filter");
      const previous = select.value;
      select.innerHTML = '<option value="">Все услуги окна</option>' + data.services.map((s) => `<option value="${s.id}">${esc(s.name)}</option>`).join("");
      select.value = previous;

      const box = $("#operator-waiting-list");
      box.innerHTML = data.waiting.length ? data.waiting.map((t) => `
        <div class="queue-item"><span class="q-number">${esc(t.number)}</span>
          <span class="q-name">${esc(t.service_name)}</span>
          ${t.priority ? '<span class="q-badge">приоритет</span>' : ""}
        </div>`).join("") : '<div class="queue-empty">В очереди к вашему окну нет ожидающих.</div>';
      $("#operator-call-next").disabled = !!data.current;
    } catch (e) {
      if (e.status === 401 || e.status === 403 || e.status === 409) { initOperator(); }
    }
  }

  async function operatorAction(ticketId, action, body = {}) {
    try {
      await api(`/api/operator/tickets/${ticketId}/${action}`, { method: "POST", body });
      toast({ start: "Обслуживание начато", complete: "Обслуживание завершено", skip: "Отмечена неявка" }[action]);
      refreshOperator();
    } catch (e) { toast(e.message); }
  }

  async function callNext() {
    const select = $("#operator-service-filter");
    const body = select.value ? { service_id: Number(select.value) } : {};
    try {
      const data = await api("/api/operator/call", { method: "POST", body });
      toast(`Вызван талон ${data.ticket.number}`);
      refreshOperator();
    } catch (e) { toast(e.message); }
  }

  // ------------------------------------------------------ Администратор
  async function initAdmin() {
    try {
      const data = await api("/api/auth/me");
      if (data.user && data.user.role === "admin") {
        state.adminUser = data.user;
        $("#admin-login").hidden = true;
        $("#admin-workspace").hidden = false;
        $("#admin-logout-btn").hidden = false;
        refreshAdmin();
        return;
      }
    } catch { /* не авторизован */ }
    state.adminUser = null;
    $("#admin-login").hidden = false;
    $("#admin-workspace").hidden = true;
    $("#admin-logout-btn").hidden = true;
  }

  async function refreshAdmin() {
    try {
      const data = await api("/api/stats");
      const s = data.stats;
      $("#stat-total").textContent = s.total;
      $("#stat-served").textContent = s.served;
      $("#stat-waiting").textContent = s.waiting;
      $("#stat-avg-wait").textContent = s.avg_wait_minutes ?? "—";
      $("#stat-avg-service").textContent = s.avg_service_minutes ?? "—";
      const max = Math.max(1, ...s.by_service.map((b) => Object.values(b.counts).reduce((a, v) => a + v, 0)));
      $("#stat-services").innerHTML = s.by_service.map((b) => {
        const total = Object.values(b.counts).reduce((a, v) => a + v, 0);
        return `<div class="stat-row"><span>${esc(b.prefix)} · ${esc(b.name)}</span>
          <span class="stat-bar"><i style="width:${Math.round((total / max) * 100)}%"></i></span>
          <strong>${total}</strong></div>`;
      }).join("");

      const [services, users] = await Promise.all([api("/api/admin/services"), api("/api/admin/users")]);
      $("#admin-services-body").innerHTML = services.services.map((s) =>
        `<tr><td>${esc(s.prefix)}</td><td>${esc(s.name)}</td><td>${esc(s.avg_minutes)}</td></tr>`).join("");
      $("#admin-users-body").innerHTML = users.users.map((u) =>
        `<tr><td>${esc(u.username)}</td><td>${u.role === "admin" ? "администратор" : "оператор"}</td>
          <td>${u.window_id ? "№ " + esc(u.window_id) : "—"}</td><td>${u.active ? "активен" : "отключён"}</td></tr>`).join("");
    } catch (e) { /* нет прав или временная ошибка */ }
  }

  // -------------------------------------------------------------- События
  function wire() {
    $$(".pill").forEach((p) => p.addEventListener("click", () => switchView(p.dataset.view)));

    $("#operator-login-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const form = ev.target;
      try {
        await api("/api/auth/login", { method: "POST", body: { username: form.username.value, password: form.password.value } });
        $("#operator-login-error").textContent = "";
        initOperator();
      } catch (e) { $("#operator-login-error").textContent = e.message; }
    });
    $("#admin-login-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const form = ev.target;
      try {
        await api("/api/auth/login", { method: "POST", body: { username: form.username.value, password: form.password.value } });
        $("#admin-login-error").textContent = "";
        initAdmin();
      } catch (e) { $("#admin-login-error").textContent = e.message; }
    });
    $("#operator-logout-btn").addEventListener("click", async () => { await api("/api/auth/logout", { method: "POST" }); initOperator(); });
    $("#admin-logout-btn").addEventListener("click", async () => { await api("/api/auth/logout", { method: "POST" }); initAdmin(); });
    $("#operator-call-next").addEventListener("click", callNext);
    $("#admin-service-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const form = ev.target;
      try {
        await api("/api/admin/services", { method: "POST", body: {
          prefix: form.prefix.value, name: form.name.value, code: form.prefix.value,
          avg_minutes: Number(form.avg_minutes.value),
        } });
        form.reset(); form.avg_minutes.value = 10;
        $("#admin-service-error").textContent = "";
        toast("Услуга добавлена");
        refreshAdmin();
      } catch (e) { $("#admin-service-error").textContent = e.message; }
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        if (state.view === "terminal") refreshMyTicket();
        if (state.view === "board") refreshBoard();
      }
    });
  }

  function clockTick() {
    $("#clock").textContent = new Date().toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  }

  async function ping() {
    try {
      await api("/api/health");
      $("#api-status").className = "status-dot ok";
      $("#api-status").innerHTML = "<i></i> сервер работает";
    } catch {
      $("#api-status").className = "status-dot bad";
      $("#api-status").innerHTML = "<i></i> нет связи";
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    wire();
    clockTick(); setInterval(clockTick, 15000);
    ping(); setInterval(ping, 20000);
    loadServices();
    refreshMyTicket();
    // периодическое обновление собственного талона, пока открыт терминал
    setInterval(() => { if (state.view === "terminal") refreshMyTicket(); }, 6000);
  });
})();
