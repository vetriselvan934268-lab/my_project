(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const state = { csrf: "", projects: [], orders: [], paymentMode: "simulated", toastTimer: 0 };
  const backdrop = $("#modal-backdrop");

  function escapeHTML(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[character]);
  }

  function money(paise) {
    return new Intl.NumberFormat("en-IN", {
      style: "currency", currency: "INR", maximumFractionDigits: 2
    }).format(Number(paise || 0) / 100);
  }

  function dateLabel(timestamp, options = { day: "numeric", month: "short", year: "numeric" }) {
    return new Intl.DateTimeFormat("en-IN", options).format(new Date(Number(timestamp) * 1000));
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined) headers["Content-Type"] = "application/json";
    if (state.csrf && options.method && options.method !== "GET") headers["X-CSRF-Token"] = state.csrf;
    const response = await fetch(path, { ...options, headers, credentials: "same-origin" });
    const contentType = response.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await response.json() : {};
    if (!response.ok) throw new Error(data.error || "Something went wrong. Please try again.");
    return data;
  }

  function toast(message) {
    const element = $("#toast");
    element.textContent = message;
    element.classList.add("show");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => element.classList.remove("show"), 3300);
  }

  function showModal(id) {
    $$(".modal", backdrop).forEach((modal) => { modal.hidden = modal.id !== id; });
    backdrop.hidden = false;
    document.body.classList.add("modal-open");
    const focusable = $("input,button", $(`#${id}`));
    if (focusable) setTimeout(() => focusable.focus(), 50);
  }

  function closeModal() {
    backdrop.hidden = true;
    document.body.classList.remove("modal-open");
  }

  function showMain() {
    document.body.classList.remove("admin-mode");
    $("#admin-shell").hidden = true;
    window.scrollTo({ top: 0, behavior: "smooth" });
  }

  function showAdmin() {
    closeModal();
    document.body.classList.add("admin-mode");
    $("#admin-shell").hidden = false;
    $("#intro-screen").hidden = true;
    window.scrollTo({ top: 0 });
    loadAdminData();
    activatePanel("overview");
  }

  function playIntro() {
    showMain();
    const intro = $("#intro-screen");
    intro.hidden = false;
    window.setTimeout(showAdmin, 2350);
  }

  function imageBackground(imageURL) {
    if (!imageURL) return "";
    return `<img class="cover-image" src="${escapeHTML(imageURL)}" alt="" loading="lazy" referrerpolicy="no-referrer">`;
  }

  function projectCard(project, index) {
    const code = String(index + 1).padStart(2, "0");
    return `<article class="project-card">
      <div class="project-cover${project.image_url ? " has-image" : ""}"${imageBackground(project.image_url)}>
        <span class="cover-code">N / ${code}</span><div class="cover-orb"></div>
        <span class="project-category">${escapeHTML(project.category)}</span>
      </div>
      <div class="project-card-content">
        <div class="project-card-heading"><h3>${escapeHTML(project.name)}</h3><span class="project-price">${money(project.price_paise)}</span></div>
        <p class="project-description">${escapeHTML(project.description)}</p>
        <div class="project-actions"><button class="button button-card-outline" data-view-project="${project.id}">View details <span>↗</span></button><button class="button button-primary" data-claim-project="${project.id}">Claim project <span>→</span></button></div>
      </div>
    </article>`;
  }

  async function loadProjects() {
    const grid = $("#project-grid");
    try {
      const { projects, payment_mode: paymentMode } = await api("/api/projects");
      if (paymentMode) state.paymentMode = paymentMode;
      state.projects = projects;
      $("#catalog-count").textContent = `${String(projects.length).padStart(2, "0")} ${projects.length === 1 ? "PROJECT" : "PROJECTS"} AVAILABLE`;
      $("#empty-state").hidden = projects.length > 0;
      grid.innerHTML = projects.map(projectCard).join("");
    } catch (error) {
      $("#catalog-count").textContent = "COLLECTION UNAVAILABLE";
      $("#empty-state").hidden = false;
      $("#empty-state h3").textContent = "We couldn’t load the collection.";
      $("#empty-state p").textContent = error.message;
    }
  }

  function findProject(id) {
    return state.projects.find((project) => String(project.id) === String(id));
  }

  function openProject(project) {
    if (!project) return;
    $("#project-modal-content").innerHTML = `
      <div class="project-detail-cover"${imageBackground(project.image_url)}></div>
      <span class="detail-category">${escapeHTML(project.category).toUpperCase()}</span>
      <h2 class="detail-title" id="project-title">${escapeHTML(project.name)}</h2>
      <p class="detail-description">${escapeHTML(project.description)}</p>
      <div class="detail-footer"><span class="detail-price">${money(project.price_paise)}</span>
      <button class="button button-primary" data-claim-project="${project.id}">Claim this project <span>→</span></button></div>`;
    showModal("project-modal");
  }

  function openCheckout(project) {
    if (!project) return;
    $("#checkout-content").innerHTML = `
      <div class="modal-kicker"><span class="status-dot"></span> SECURE PROJECT CHECKOUT</div>
      <h2 id="checkout-title">Make it yours.</h2>
      <p class="modal-subtitle">Enter an email for order updates and verified project access.</p>
      <div class="checkout-summary"><span>${escapeHTML(project.name)}</span><b>${money(project.price_paise)}</b></div>
      <form id="checkout-form">
        <label for="customer-email">Email address</label><input id="customer-email" name="customer_email" type="email" autocomplete="email" maxlength="254" required placeholder="you@example.com">
        <label for="customer-phone">Phone number <span class="field-hint">(optional, for SMS updates)</span></label><input id="customer-phone" name="customer_phone" type="tel" autocomplete="tel" maxlength="30" placeholder="+91 98765 43210">
        <div class="payment-instructions"><strong>Payment protection.</strong> Project access is unlocked only after the server verifies your payment. Never share a UPI PIN, OTP, or banking password.</div>
        <p class="form-error" id="checkout-error" role="alert"></p>
        <button class="button button-primary button-full" id="checkout-submit" type="submit" ${state.paymentMode === "disabled" ? "disabled" : ""}>${state.paymentMode === "simulated" ? "Create development order" : state.paymentMode === "razorpay" ? "Continue to secure payment" : "Payments unavailable"} <span>→</span></button>
      </form>
      <p class="payment-safe">Payment mode: <b>${state.paymentMode === "simulated" ? "development simulation — no money is transferred" : state.paymentMode === "razorpay" ? "Razorpay secure checkout" : "not configured — checkout is unavailable"}</b></p>`;
    showModal("checkout-modal");
    $("#checkout-form").addEventListener("submit", (event) => createOrder(event, project));
  }

  function setCheckoutError(message) {
    const error = $("#checkout-error");
    if (error) error.textContent = message;
  }

  async function createOrder(event, project) {
    event.preventDefault();
    const form = event.currentTarget;
    const button = $("#checkout-submit");
    button.disabled = true;
    button.textContent = "Preparing your order…";
    setCheckoutError("");
    const formData = new FormData(form);
    try {
      const order = await api("/api/orders", {
        method: "POST",
        body: JSON.stringify({
          project_id: project.id,
          customer_email: formData.get("customer_email"),
          customer_phone: formData.get("customer_phone")
        })
      });
      if (order.payment_mode === "simulated") {
        showPendingOrder(order, project);
      } else {
        await beginRazorpay(order, project, formData);
      }
    } catch (error) {
      setCheckoutError(error.message);
      button.disabled = false;
      button.innerHTML = "Try again <span>→</span>";
    }
  }

  function showPendingOrder(order, project) {
    $("#checkout-content").innerHTML = `
      <div class="modal-kicker"><span class="status-dot"></span> ORDER CREATED</div>
      <h2 id="checkout-title">One last step.</h2>
      <p class="modal-subtitle">Your order is pending. In development mode, the next button simulates a payment verification—no real money moves.</p>
      <div class="checkout-summary"><span>${escapeHTML(project.name)}</span><b>${money(order.amount_paise)}</b></div>
      <p class="checkout-order">ORDER ID&nbsp;&nbsp; ${escapeHTML(order.order_id)}</p>
      <div class="payment-instructions"><strong>Payment status: pending.</strong> Scanning a QR code alone never unlocks a project. This development-only simulation exercises the verified-order flow.</div>
      <p class="form-error" id="checkout-error" role="alert"></p>
      <button class="button button-primary button-full" id="simulate-payment">Simulate verified payment <span>✓</span></button>
      <p class="payment-safe">DEVELOPMENT MODE · NO PAYMENT IS PROCESSED</p>`;
    $("#simulate-payment").addEventListener("click", async (event) => {
      const button = event.currentTarget;
      button.disabled = true;
      button.textContent = "Verifying payment…";
      try {
        await api(`/api/orders/${encodeURIComponent(order.order_id)}/simulate`, { method: "POST", body: "{}" });
        showOrderSuccess(order.order_id);
      } catch (error) {
        setCheckoutError(error.message);
        button.disabled = false;
        button.innerHTML = "Try verification again <span>↻</span>";
      }
    });
  }

  async function beginRazorpay(order, project, formData) {
    if (!window.Razorpay) {
      await new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "https://checkout.razorpay.com/v1/checkout.js";
        script.onload = resolve;
        script.onerror = () => reject(new Error("Secure payment checkout couldn’t load. Please try again."));
        document.head.appendChild(script);
      });
    }
    const checkout = new window.Razorpay({
      key: order.key_id,
      amount: order.amount_paise,
      currency: "INR",
      name: "NEXORA HUB",
      description: project.name,
      order_id: order.gateway_order_id,
      prefill: { email: formData.get("customer_email"), contact: formData.get("customer_phone") || "" },
      theme: { color: "#77d9ed" },
      modal: { ondismiss: () => toast("Payment not completed. Your order remains pending.") },
      handler: async (response) => {
        try {
          await api(`/api/orders/${encodeURIComponent(order.order_id)}/verify`, {
            method: "POST", body: JSON.stringify(response)
          });
          showOrderSuccess(order.order_id);
        } catch (error) {
          setCheckoutError(`${error.message} Your order is not unlocked yet. Contact support with order ${order.order_id}.`);
          toast("Payment verification is pending. Project access remains locked.");
        }
      }
    });
    $("#checkout-content").innerHTML = `
      <div class="modal-kicker"><span class="status-dot"></span> RAZORPAY SECURE CHECKOUT</div>
      <h2 id="checkout-title">Complete your order.</h2>
      <p class="modal-subtitle">Your payment is still pending. Complete checkout to receive verified access.</p>
      <div class="checkout-summary"><span>${escapeHTML(project.name)}</span><b>${money(order.amount_paise)}</b></div>
      <p class="checkout-order">ORDER ID&nbsp;&nbsp; ${escapeHTML(order.order_id)}</p>
      <div class="payment-instructions"><strong>Payment status: pending.</strong> Access unlocks only after the server verifies a captured payment. Never share your UPI PIN or OTP.</div>
      <p class="form-error" id="checkout-error" role="alert"></p>
      <button class="button button-primary button-full" id="open-gateway-checkout">Pay securely with Razorpay <span>↗</span></button>
      <p class="payment-safe">SECURE GATEWAY CHECKOUT · INR</p>`;
    showModal("checkout-modal");
    $("#open-gateway-checkout").addEventListener("click", () => checkout.open());
  }

  async function showOrderSuccess(orderId) {
    try {
      const order = await api(`/api/orders/${encodeURIComponent(orderId)}`);
      if (order.status !== "paid") throw new Error("Payment has not been verified yet.");
      $("#checkout-content").innerHTML = `
        <div class="success-mark">✓</div><div class="modal-kicker">PAYMENT VERIFIED</div>
        <h2 id="checkout-title">It’s yours.</h2>
        <p class="modal-subtitle">Your payment is confirmed. Your project access is ready.</p>
        <div class="checkout-summary"><span>${escapeHTML(order.project_name)}</span><b>${money(order.amount_paise)}</b></div>
        <p class="checkout-order">ORDER ID&nbsp;&nbsp; ${escapeHTML(order.order_id)}</p>
        <a class="button button-primary button-full" href="${escapeHTML(order.website_url)}" target="_blank" rel="noopener noreferrer">Open your project <span>↗</span></a>
        <a class="success-link" href="${escapeHTML(order.website_url)}" target="_blank" rel="noopener noreferrer">${escapeHTML(order.website_url)}</a>
        <p class="payment-safe">A confirmation has been sent to your email when notifications are configured.</p>`;
      showModal("checkout-modal");
      toast("Payment verified. Project access unlocked.");
    } catch (error) {
      setCheckoutError(error.message);
    }
  }

  function activatePanel(name) {
    $$(".admin-panel").forEach((panel) => panel.classList.toggle("active", panel.id === `panel-${name}`));
    $$(".admin-nav-item").forEach((item) => item.classList.toggle("active", item.dataset.panel === name));
    const active = $(`.admin-nav-item[data-panel="${name}"]`);
    $("#admin-breadcrumb").textContent = active ? active.textContent.trim().toUpperCase() : name.toUpperCase();
    if (name === "add-project") resetProjectForm();
    if (name === "manage-projects") loadAdminProjects();
    if (name === "payments" || name === "customers") loadAdminOrders();
    if (name === "notifications") loadNotifications();
  }

  async function loadAdminData() {
    try {
      const data = await api("/api/admin/summary");
      state.paymentMode = data.payment_mode || state.paymentMode;
      $("#stat-projects").textContent = data.summary.projects;
      $("#stat-orders").textContent = data.summary.orders;
      $("#stat-paid").textContent = data.summary.paid_orders;
      $("#stat-revenue").textContent = money(data.summary.revenue);
      $("#payment-mode-info").textContent = state.paymentMode === "simulated"
        ? "Development simulation is enabled. No real money is transferred."
        : state.paymentMode === "razorpay"
          ? "Razorpay checkout is enabled. Payments unlock only after server-side signature and capture verification."
          : "Payments are disabled. Configure Razorpay for production; simulated payments are blocked in production.";
      $("#payment-mode-pill").textContent = state.paymentMode === "simulated" ? "DEVELOPMENT SIMULATION" : state.paymentMode === "razorpay" ? "RAZORPAY VERIFIED" : "PAYMENTS DISABLED";
      const orders = data.recent_orders || [];
      $("#recent-orders").innerHTML = orders.map((order) => `<tr>
        <td><span class="order-id">${escapeHTML(order.id)}</span></td><td>${escapeHTML(order.project_name)}</td>
        <td>${escapeHTML(order.customer_email)}</td><td>${money(order.amount_paise)}</td>
        <td><span class="status-pill ${escapeHTML(order.status)}">${escapeHTML(order.status)}</span></td></tr>`).join("");
      $("#recent-empty").hidden = orders.length > 0;
    } catch (error) {
      toast(error.message);
      if (/log in|session/i.test(error.message)) showMain();
    }
  }

  async function loadAdminProjects() {
    try {
      const { projects } = await api("/api/admin/projects");
      state.adminProjects = projects;
      const grid = $("#admin-project-grid");
      grid.innerHTML = projects.map((project, index) => `<article class="admin-project-card">
        <div class="project-cover${project.image_url ? " has-image" : ""}"${imageBackground(project.image_url)}><span class="cover-code">N / ${String(index + 1).padStart(2, "0")}</span><div class="cover-orb"></div><span class="project-category">${escapeHTML(project.category)}</span></div>
        <div class="admin-project-card-content"><h3>${escapeHTML(project.name)}</h3><p>${escapeHTML(project.description)}</p>
        <div class="admin-project-meta"><span>${money(project.price_paise)}</span><span>${project.published === false ? "UNPUBLISHED" : "LIVE"}</span></div>
        <div class="admin-project-actions"><button class="small-action" data-edit-project="${project.id}">Edit details</button><button class="small-action danger" data-delete-project="${project.id}">Remove</button></div></div></article>`).join("");
      $("#admin-project-empty").hidden = projects.length > 0;
    } catch (error) { toast(error.message); }
  }

  async function loadAdminOrders() {
    try {
      const { orders } = await api("/api/admin/orders");
      state.orders = orders;
      if ($("#payments-table")) {
        $("#payments-table").innerHTML = orders.map((order) => `<tr>
          <td><span class="order-id">${escapeHTML(order.id)}</span></td><td>${escapeHTML(order.project_name)}</td>
          <td>${escapeHTML(order.customer_email)}</td><td>${money(order.amount_paise)}</td>
          <td><span class="status-pill ${escapeHTML(order.status)}">${escapeHTML(order.status)}</span></td>
          <td>${dateLabel(order.created_at)}</td></tr>`).join("");
        $("#payments-empty").hidden = orders.length > 0;
      }
      const customers = new Map();
      orders.forEach((order) => {
        if (!customers.has(order.customer_email)) customers.set(order.customer_email, { email: order.customer_email, phone: order.customer_phone, orders: 0, spent: 0 });
        const customer = customers.get(order.customer_email);
        customer.orders++;
        if (order.status === "paid") customer.spent += Number(order.amount_paise);
      });
      $("#customer-grid").innerHTML = [...customers.values()].map((customer) => `<article class="customer-card">
        <b>${escapeHTML(customer.email)}</b><span>${escapeHTML(customer.phone || "Phone not provided")}</span>
        <small>${customer.orders} ${customer.orders === 1 ? "ORDER" : "ORDERS"} · ${money(customer.spent)} VERIFIED</small></article>`).join("");
      $("#customer-empty").hidden = customers.size > 0;
    } catch (error) { toast(error.message); }
  }

  async function loadNotifications() {
    try {
      const { notifications } = await api("/api/admin/notifications");
      $("#notification-list").innerHTML = notifications.map((item) => `<article class="activity-row">
        <span class="activity-icon">${item.channel === "email" ? "✉" : "◉"}</span>
        <div class="activity-copy"><b>${escapeHTML(item.event.replaceAll("_", " "))} · ${escapeHTML(item.status)}</b>
        <small>${escapeHTML(item.channel)} → ${escapeHTML(item.recipient)} · order ${escapeHTML(item.order_id)}${item.detail ? ` · ${escapeHTML(item.detail)}` : ""}</small></div>
        <span class="activity-time">${dateLabel(item.created_at, { hour: "2-digit", minute: "2-digit", day: "numeric", month: "short" })}</span>
      </article>`).join("");
      $("#notification-empty").hidden = notifications.length > 0;
    } catch (error) { toast(error.message); }
  }

  function resetProjectForm() {
    const form = $("#project-form");
    if (!form) return;
    form.reset();
    form.dataset.editing = "false";
    $("#project-error").textContent = "";
    $("#publish-button").innerHTML = "Publish project <span>→</span>";
  }

  function editProject(id) {
    const project = (state.adminProjects || []).find((item) => String(item.id) === String(id));
    if (!project) return;
    activatePanel("add-project");
    const form = $("#project-form");
    form.dataset.editing = "true";
    form.elements.project_id.value = project.id;
    ["name", "description", "website_url", "image_url", "category", "contact_email"].forEach((key) => { form.elements[key].value = project[key] || ""; });
    form.elements.price.value = (project.price_paise / 100).toFixed(2);
    $("#publish-button").innerHTML = "Save changes <span>→</span>";
    $("#admin-breadcrumb").textContent = "EDIT PROJECT";
  }

  async function submitProject(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const button = $("#publish-button");
    button.disabled = true;
    $("#project-error").textContent = "";
    const formData = new FormData(form);
    const project = Object.fromEntries(["name", "description", "website_url", "price", "image_url", "category", "contact_email"]
      .map((key) => [key, formData.get(key)]));
    const id = formData.get("project_id");
    try {
      await api(id ? `/api/admin/projects/${encodeURIComponent(id)}` : "/api/admin/projects", {
        method: id ? "PATCH" : "POST", body: JSON.stringify(project)
      });
      toast(id ? "Project details updated." : "Your project is live on the marketplace.");
      form.reset();
      form.elements.project_id.value = "";
      form.dataset.editing = "false";
      $("#publish-button").innerHTML = "Publish project <span>→</span>";
      loadAdminData();
      loadAdminProjects();
      loadProjects();
    } catch (error) {
      $("#project-error").textContent = error.message;
    } finally { button.disabled = false; }
  }

  async function deleteProject(id) {
    if (!window.confirm("Remove this project from the marketplace?")) return;
    try {
      await api(`/api/admin/projects/${encodeURIComponent(id)}`, { method: "DELETE" });
      toast("Project removed from the marketplace.");
      loadAdminProjects();
      loadAdminData();
      loadProjects();
    } catch (error) { toast(error.message); }
  }

  $("#year").textContent = new Date().getFullYear();
  $("#admin-date").textContent = dateLabel(Date.now() / 1000, { weekday: "short", day: "numeric", month: "short" });
  $("#nav-login").addEventListener("click", () => { $("#login-error").textContent = ""; showModal("login-modal"); });
  $("#cta-login").addEventListener("click", () => { $("#login-error").textContent = ""; showModal("login-modal"); });
  $("#menu-toggle").addEventListener("click", (event) => {
    const nav = $(".topnav");
    const isOpen = nav.classList.toggle("open");
    event.currentTarget.setAttribute("aria-expanded", String(isOpen));
  });
  $$("[data-home]").forEach((link) => link.addEventListener("click", (event) => { event.preventDefault(); showMain(); }));
  $("#view-site").addEventListener("click", (event) => { event.preventDefault(); showMain(); });
  $$("[data-close]").forEach((button) => button.addEventListener("click", closeModal));
  backdrop.addEventListener("click", (event) => { if (event.target === backdrop) closeModal(); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape" && !backdrop.hidden) closeModal(); });
  $("#project-form").addEventListener("submit", submitProject);
  $("#logout-button").addEventListener("click", async () => {
    try { await api("/api/logout", { method: "POST", body: "{}" }); }
    catch (error) { toast(error.message); }
    state.csrf = "";
    showMain();
    toast("You have been signed out.");
  });
  $("#login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("button[type=submit]", event.currentTarget);
    const form = new FormData(event.currentTarget);
    button.disabled = true;
    $("#login-error").textContent = "";
    try {
      const result = await api("/api/login", { method: "POST", body: JSON.stringify({ email: form.get("email"), password: form.get("password") }) });
      state.csrf = result.csrf;
      closeModal();
      playIntro();
    } catch (error) {
      $("#login-error").textContent = error.message;
    } finally { button.disabled = false; }
  });
  document.addEventListener("click", (event) => {
    const claim = event.target.closest("[data-claim-project]");
    if (claim) {
      event.preventDefault();
      closeModal();
      openCheckout(findProject(claim.dataset.claimProject));
      return;
    }
    const details = event.target.closest("[data-view-project]");
    if (details) { openProject(findProject(details.dataset.viewProject)); return; }
    const edit = event.target.closest("[data-edit-project]");
    if (edit) { editProject(edit.dataset.editProject); return; }
    const remove = event.target.closest("[data-delete-project]");
    if (remove) deleteProject(remove.dataset.deleteProject);
    const panel = event.target.closest("[data-panel], [data-go]");
    if (panel) {
      const name = panel.dataset.panel || panel.dataset.go;
      activatePanel(name);
      window.scrollTo({ top: 0, behavior: "smooth" });
    }
  });

  loadProjects();
  api("/api/session").then((session) => {
    if (session.authenticated) {
      state.csrf = session.csrf;
      playIntro();
    }
  }).catch((error) => console.error("Could not verify owner session:", error));
})();
