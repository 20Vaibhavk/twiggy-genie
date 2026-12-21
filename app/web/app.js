// Genie web app: streaming chat, visible tool calls, a live cart panel and voice in/out.
const state = {
  token: localStorage.getItem("twiggy_token") || null,
  user: null,
  history: [],
  voiceOut: false,
  orderSource: null,
};

const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const res = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
      ...(options.headers || {}),
    },
  });
  const text = await res.text();
  const body = text ? JSON.parse(text) : null;
  if (!res.ok) throw new Error(body?.detail?.message || body?.detail || "Request failed");
  return body;
}

function showApp() {
  $("auth").classList.add("hidden");
  $("app").classList.remove("hidden");
  $("who").textContent = `${state.user.name || state.user.email} · ${state.user.city} · ${state.user.diet}` +
    (state.user.allergens.length ? ` · no ${state.user.allergens.join(", ")}` : "");
  refreshCart();
  loadNearby();
}

function signOut() {
  localStorage.removeItem("twiggy_token");
  location.reload();
}

// --- auth -------------------------------------------------------------------
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("auth-error").textContent = "";
  try {
    const body = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ email: $("email").value, password: $("password").value }),
    });
    state.token = body.token; state.user = body.user;
    localStorage.setItem("twiggy_token", body.token);
    showApp();
  } catch (err) { $("auth-error").textContent = err.message; }
});

$("show-signup").addEventListener("click", (event) => {
  event.preventDefault();
  $("signup-form").classList.toggle("hidden");
});

$("signup-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("auth-error").textContent = "";
  try {
    const body = await api("/api/auth/signup", {
      method: "POST",
      body: JSON.stringify({
        email: $("su-email").value, password: $("su-password").value, name: $("su-name").value,
        city: $("su-city").value, address: $("su-address").value, diet: $("su-diet").value,
        allergens: $("su-allergens").value.split(",").map((s) => s.trim()).filter(Boolean),
      }),
    });
    state.token = body.token; state.user = body.user;
    localStorage.setItem("twiggy_token", body.token);
    showApp();
  } catch (err) { $("auth-error").textContent = err.message; }
});

$("signout").addEventListener("click", signOut);

// --- chat -------------------------------------------------------------------
function addMessage(kind, text = "") {
  const el = document.createElement("div");
  el.className = `msg ${kind}`;
  const p = document.createElement("p");
  p.textContent = text;
  el.appendChild(p);
  $("messages").appendChild(el);
  $("messages").scrollTop = $("messages").scrollHeight;
  return { el, p };
}

function addChip(label, ok = null) {
  $("trace").classList.remove("hidden");
  const chip = document.createElement("span");
  chip.className = "chip" + (ok === true ? " ok" : ok === false ? " bad" : "");
  chip.textContent = label;
  $("trace").appendChild(chip);
  $("trace").scrollTop = $("trace").scrollHeight;
  return chip;
}

function speak(text) {
  if (!state.voiceOut || !window.speechSynthesis || !text) return;
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = "en-IN";
  utterance.rate = 1.02;
  speechSynthesis.cancel();
  speechSynthesis.speak(utterance);
}

async function sendMessage(text) {
  if (!text.trim()) return;
  addMessage("user", text);
  $("message").value = "";
  $("trace").innerHTML = "";
  $("trace").classList.add("hidden");
  const bubble = addMessage("agent");
  const cursor = document.createElement("span");
  cursor.className = "cursor";
  bubble.p.appendChild(cursor);
  let full = "";

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${state.token}` },
      body: JSON.stringify({ message: text, history: state.history }),
    });
    if (!res.ok) throw new Error(`Chat failed (${res.status})`);
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const part of parts) {
        const line = part.trim();
        if (!line.startsWith("data:")) continue;
        const event = JSON.parse(line.slice(5).trim());
        if (event.type === "token") {
          full += event.text;
          bubble.p.textContent = full;
          bubble.p.appendChild(cursor);
          $("messages").scrollTop = $("messages").scrollHeight;
        } else if (event.type === "tool_call") {
          addChip(`${event.name}(${summariseArgs(event.args)})`);
        } else if (event.type === "tool_result") {
          const chips = $("trace").querySelectorAll(".chip");
          const last = chips[chips.length - 1];
          if (last) { last.classList.add(event.ok ? "ok" : "bad"); last.textContent += event.ok ? " ✓" : " ✗"; }
          if (event.result && event.result.items) renderCart(event.result);
        } else if (event.type === "cart") {
          renderCart(event.cart);
        } else if (event.type === "order") {
          showOrder(event.order);
        } else if (event.type === "error") {
          bubble.p.textContent = `Something went wrong: ${event.message}`;
        }
      }
    }
  } catch (err) {
    bubble.p.textContent = `Something went wrong: ${err.message}`;
  }
  cursor.remove();
  bubble.p.textContent = full || bubble.p.textContent;
  if (full) {
    state.history.push({ role: "user", text }, { role: "assistant", text: full });
    speak(full);
  }
  refreshCart();
}

function summariseArgs(args) {
  if (!args) return "";
  return Object.entries(args).map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");
}

$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  sendMessage($("message").value);
});

// --- cart -------------------------------------------------------------------
function renderCart(cart) {
  const box = $("cart");
  box.innerHTML = "";
  if (!cart || !cart.items || !cart.items.length) {
    box.classList.add("empty");
    box.innerHTML = '<p class="muted">Nothing in the cart yet.</p>';
    $("cart-total").classList.add("hidden");
    $("cart-count").textContent = "0";
    return;
  }
  box.classList.remove("empty");
  cart.items.forEach((item) => {
    const row = document.createElement("div");
    row.className = "cart-item";
    row.innerHTML = `<span class="name">${item.name}</span><span class="price">₹${item.line_total}</span>
      <span class="qty">${item.qty} × ₹${item.unit_price}${item.allergens.length ? " · contains " + item.allergens.join(", ") : ""}</span>`;
    box.appendChild(row);
  });
  $("cart-count").textContent = cart.items.reduce((n, i) => n + i.qty, 0);
  $("cart-total").classList.remove("hidden");
  $("cart-total").innerHTML = `<span>Subtotal ₹${cart.subtotal} · delivery ₹${cart.delivery_fee}</span><span>₹${cart.total}</span>`;
}

async function refreshCart() {
  if (!state.token) return;
  try { renderCart(await api("/api/cart")); } catch (e) { /* ignore */ }
}

// --- order tracking ---------------------------------------------------------
function showOrder(order) {
  if (!order || !order.order_id) return;
  $("order-panel").hidden = false;
  $("order-status").textContent = order.status.replaceAll("_", " ");
  $("order-body").innerHTML = `<div><b>${order.restaurant_name}</b> · ₹${order.total} · ${order.eta_minutes} min</div>
    <div>${order.items.map((i) => `${i.qty}× ${i.name}`).join(", ")}</div>
    <div>${order.address || ""}</div>`;
  renderTimeline(order.timeline);
  if (state.orderSource) state.orderSource.close();
  const source = new EventSource(`/api/orders/${order.order_id}/events?token=${encodeURIComponent(state.token)}`);
  state.orderSource = source;
  source.addEventListener("status", (event) => {
    const data = JSON.parse(event.data);
    $("order-status").textContent = data.status.replaceAll("_", " ");
    renderTimeline(data.timeline);
  });
  source.addEventListener("done", () => source.close());
}

function renderTimeline(timeline) {
  const order = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"];
  const done = new Set((timeline || []).map((e) => e.status));
  $("timeline").innerHTML = order.map((status) =>
    `<li class="${done.has(status) ? "done" : ""}">${status.replaceAll("_", " ").toLowerCase()}</li>`).join("");
}

// --- nearby -----------------------------------------------------------------
async function loadNearby() {
  try {
    const data = await api("/api/restaurants");
    $("nearby").innerHTML = data.restaurants.map((r) =>
      `<div><b>${r.name}</b><span>${r.cuisine} · ★${r.rating} · ${r.eta_minutes} min</span></div>`).join("");
  } catch (e) { $("nearby").textContent = ""; }
}

// --- voice ------------------------------------------------------------------
$("voice-toggle").addEventListener("click", () => {
  state.voiceOut = !state.voiceOut;
  $("voice-toggle").textContent = state.voiceOut ? "🔊 Voice on" : "🔈 Voice off";
  if (!state.voiceOut && window.speechSynthesis) speechSynthesis.cancel();
});

let recogniser = null;
$("mic").addEventListener("click", () => {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Recognition) { addMessage("system", "This browser has no speech recognition. Chrome works."); return; }
  if (recogniser) { recogniser.stop(); recogniser = null; $("mic").classList.remove("recording"); return; }
  recogniser = new Recognition();
  recogniser.lang = "en-IN";
  recogniser.interimResults = true;
  recogniser.continuous = false;
  $("mic").classList.add("recording");
  recogniser.onresult = (event) => {
    const transcript = Array.from(event.results).map((r) => r[0].transcript).join(" ");
    $("message").value = transcript;
    if (event.results[event.results.length - 1].isFinal) {
      $("mic").classList.remove("recording");
      recogniser = null;
      sendMessage(transcript);
    }
  };
  recogniser.onerror = () => { $("mic").classList.remove("recording"); recogniser = null; };
  recogniser.onend = () => { $("mic").classList.remove("recording"); };
  recogniser.start();
});

// --- boot -------------------------------------------------------------------
(async function boot() {
  if (!state.token) return;
  try {
    state.user = await api("/api/me");
    showApp();
  } catch (err) {
    localStorage.removeItem("twiggy_token");
  }
})();
