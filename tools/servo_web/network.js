"use strict";

(() => {
  const get = id => document.getElementById(id);
  const form = get("network-form");
  const control = new URL(location.href);
  control.port = "8765";
  control.pathname = "/";
  get("control-link").href = control.href;
  let submitting = false;
  let waiting = false;
  let refreshRunning = false;
  let manualAp = false;

  async function request(path, options) {
    const response = await fetch(path, {...options, cache: "no-store", signal: AbortSignal.timeout(6500)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "配网服务暂不可用。");
    return data;
  }

  async function refresh() {
    if (refreshRunning) return;
    refreshRunning = true;
    try {
      const state = await request("/api/network");
      get("network-state").textContent = state.pending ? "正在连接" : state.ready ? "已连接"
        : state.hotspot_active ? "备用热点已开启" : "等待 Wi-Fi";
      get("network-current").textContent = state.connected ? `${state.connected.ssid} · ${state.connected.address}` : "等待连接";
      get("network-preferred").textContent = state.preferred_ssid || "使用系统已保存的网络";
      get("network-hotspot").textContent = state.hotspot_ssid
        ? `${state.hotspot_ssid} · ${state.hotspot_active ? `${state.hotspot_address} · 无密码` : "待命"}` : "—";
      manualAp = Boolean(state.hotspot_manual);
      get("network-ap-toggle").textContent = manualAp ? "恢复自动模式" : "开启 AP";
      get("network-ap-toggle").disabled = submitting || Boolean(state.pending);
      const needsKey = state.setup_key_required !== false;
      get("network-key-label").hidden = !needsKey;
      form.elements.key.required = needsKey;
      form.elements.key.disabled = !needsKey;
      get("network-detail").textContent = state.detail || (state.hotspot_active
        ? `连接热点后，可从 ${state.hotspot_address}:8765 打开控制台。` : "");
      get("network-submit").disabled = submitting || Boolean(state.pending);
      if (waiting && !state.pending) {
        waiting = false;
        get("network-result").textContent = state.ready && state.connected ? `已连接，新地址 ${state.connected.address}`
          : state.detail || "等待网络，断开后可连接备用热点。";
      }
    } catch {
      get("network-state").textContent = waiting ? "等待新网络" : "配网服务未连接";
    } finally {
      refreshRunning = false;
    }
  }

  get("network-ap-toggle").addEventListener("click", async event => {
    if (submitting) return;
    const button = event.currentTarget;
    const manual = !manualAp;
    submitting = true;
    button.disabled = true;
    try {
      await request("/api/hotspot", {method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({manual})});
      get("network-result").textContent = manual ? "正在开启开放热点。" : "正在恢复自动模式。";
    } catch (error) {
      get("network-result").textContent = error.message;
    } finally {
      submitting = false;
      refresh();
    }
  });

  get("network-scan").addEventListener("click", async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const {networks} = await request("/api/networks");
      get("network-list").replaceChildren(...networks.map(network => new Option(`${network.signal}%`, network.ssid)));
      get("network-result").textContent = networks.length ? `找到 ${networks.length} 个网络` : "可直接输入 Wi-Fi 名称";
    } catch (error) {
      get("network-result").textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submitting) return;
    const values = new FormData(form);
    const body = {ssid: values.get("ssid"), password: values.get("password"), key: values.get("key") || "",
      hidden: values.has("hidden")};
    submitting = true;
    const button = get("network-submit");
    button.disabled = true;
    get("network-result").textContent = "正在提交…";
    try {
      await request("/api/network", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
      form.elements.password.value = "";
      form.elements.key.value = "";
      waiting = true;
      get("network-result").textContent = "已接收，正在连接。若页面断开，请加入备用热点。";
    } catch (error) {
      get("network-result").textContent = error.message;
    } finally {
      submitting = false;
      button.disabled = false;
      refresh();
    }
  });

  setInterval(refresh, 3000);
  refresh();
})();
