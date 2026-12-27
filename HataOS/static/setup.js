/* Налаштування → Система. Поля будуються зі схеми сервера (system/settings_store.py).
   Використовує el(), escapeHtml(), openModal(), closeModal() та fetch з index.html. */
(() => {
  const API = "/api/v1/setup";
  const attr = (v) => escapeHtml(v ?? "");
  let groups = [];
  let battery = null;

  async function call(method, path, body) {
    const r = await fetch(API + path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      const d = data.detail;
      throw new Error(typeof d === "string" ? d : "Перевір, чи всі числа заповнені правильно.");
    }
    return data;
  }

  function status(id, text, ok) {
    const node = el(id);
    if (!node) return;
    node.textContent = text;
    node.style.color = ok == null ? "" : ok ? "var(--ok)" : "var(--bad)";
  }

  function fieldHtml(f) {
    const secret = f.type === "password";
    const ph = secret && f.is_set ? "•••••• збережено, впиши лише щоб змінити" : f.placeholder;
    return `<label style="display:block;margin-top:10px">
      <span class="k">${escapeHtml(f.label)}</span>
      <input data-setup-key="${attr(f.key)}" type="${secret ? "password" : "text"}" value="${attr(f.value)}"
        placeholder="${attr(ph)}" autocomplete="${secret ? "new-password" : "off"}" style="margin-top:4px"
        ${f.type === "int" || f.type === "float" ? 'inputmode="decimal"' : ""} />
      ${f.hint ? `<span class="k" style="font-size:11px">${escapeHtml(f.hint)}</span>` : ""}
    </label>`;
  }

  function groupHtml(g) {
    const tools = [];
    if (g.detect) tools.push(`<button type="button" class="mini-btn" data-setup-detect="${attr(g.detect)}">Знайти автоматично</button>`);
    if (g.test) tools.push(`<button type="button" class="mini-btn" data-setup-test="${attr(g.test)}">Перевірити підключення</button>`);
    return `<details class="item"><summary style="cursor:pointer;font-weight:600">${escapeHtml(g.title)}</summary>
      ${g.fields.map(fieldHtml).join("")}
      ${tools.length ? `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px">${tools.join("")}</div>
        <div class="k" id="setupMsg-${attr(g.test)}" aria-live="polite" style="margin-top:6px"></div>` : ""}
    </details>`;
  }

  function batteryRowHtml(b) {
    return `<div class="setup-bat-row" style="display:flex;flex-wrap:wrap;gap:6px;align-items:end;margin-top:8px">
      <label style="flex:3 1 160px"><span class="k">Модель</span><input data-b="name" value="${attr(b.name)}" /></label>
      <label style="flex:1 1 70px"><span class="k">Вольт</span><input data-b="voltage" inputmode="decimal" value="${attr(b.voltage)}" /></label>
      <label style="flex:1 1 70px"><span class="k">А·год</span><input data-b="ah" inputmode="decimal" value="${attr(b.ah)}" /></label>
      <label style="flex:1 1 60px"><span class="k">Штук</span><input data-b="count" inputmode="numeric" value="${attr(b.count || 1)}" /></label>
      <button type="button" class="mini-btn" data-b-remove aria-label="Прибрати акумулятор">✕</button>
    </div>`;
  }

  function option(value, title, current) {
    return `<option value="${attr(value)}"${String(value) === String(current) ? " selected" : ""}>${escapeHtml(title)}</option>`;
  }

  function batteryHtml(b) {
    const row = (label, html, hint = "") => `<label style="display:block;margin-top:10px"><span class="k">${label}</span>${html}
      ${hint ? `<span class="k" style="font-size:11px">${hint}</span>` : ""}</label>`;
    const rows = b.batteries.length ? b.batteries : [{ name: "", voltage: defaultVoltage(b.chemistry, b.system_voltage), ah: "", count: 1 }];
    return `<details class="item" id="setupBattery"><summary style="cursor:pointer;font-weight:600">🔋 Інвертор і батареї</summary>
      <div class="k" style="margin-top:6px">З цього рахується заряд у відсотках і на скільки годин вистачить.</div>
      ${row("Модель інвертора", `<input id="batInvName" value="${attr(b.inverter_name)}" />`)}
      ${row("Повна потужність інвертора, ВА", `<input id="batRated" inputmode="decimal" value="${attr(b.inverter_rated_w)}" />`,
        "Саме ВА, а не Вт: 3000VA/2400W → 3000. Від цього числа інвертор зазвичай рахує навантаження у %.")}
      ${row("Власне споживання інвертора, Вт", `<input id="batIdle" inputmode="decimal" value="${attr(b.idle_w)}" />`, "Є в паспорті, зазвичай 25–60 Вт.")}
      ${row("Напруга системи", `<select id="batSystem">${[12, 24, 48].map((v) => option(v, `${v} В`, b.system_voltage)).join("")}</select>`)}
      ${row("Тип батарей", `<select id="batChem">${Object.entries(b.chemistries).map(([k, c]) => option(k, c.title, b.chemistry)).join("")}</select>`)}
      <div class="k" style="margin-top:12px">Акумулятори (вольти й А·год з наклейки)</div>
      <div id="batRows">${rows.map(batteryRowHtml).join("")}</div>
      <button type="button" class="mini-btn" id="batAdd" style="margin-top:8px">+ Додати акумулятор</button>
      ${row("Скільки % ємності реально використовується", `<input id="batUsable" inputmode="decimal" value="${attr(b.usable_pct)}" />`,
        "До моменту, коли інвертор вимикається. LiFePO4 ≈ 95, свинцеві ≈ 50.")}
      ${row("Корисна ємність вручну, Вт·год", `<input id="batManual" inputmode="decimal" value="${attr(b.capacity_wh)}" />`, "Порожньо — порахувати з акумуляторів вище.")}
      <div id="batSummary" class="k" style="margin-top:10px;font-size:13px"></div>
      <button type="button" class="mini-btn" id="batSave" style="margin-top:8px">Зберегти батареї</button>
      <span class="k" id="batMsg" aria-live="polite"></span>
    </details>`;
  }

  const num = (v) => {
    const s = String(v ?? "").trim().replace(",", ".");
    return s === "" ? null : Number(s);
  };

  function defaultVoltage(chem, system) {
    return +((battery.chemistries[chem].voltage * Number(system)) / 24).toFixed(1);
  }

  function readBattery() {
    const batteries = [...document.querySelectorAll("#batRows .setup-bat-row")].map((r) => {
      const get = (k) => r.querySelector(`[data-b="${k}"]`).value;
      return { name: get("name").trim(), voltage: num(get("voltage")), ah: num(get("ah")), count: num(get("count")) };
    });
    return {
      inverter_name: el("batInvName").value.trim(),
      inverter_rated_w: num(el("batRated").value),
      idle_w: num(el("batIdle").value),
      system_voltage: Number(el("batSystem").value),
      chemistry: el("batChem").value,
      batteries,
      usable_pct: num(el("batUsable").value),
      capacity_wh: num(el("batManual").value),
    };
  }

  function updateSummary() {
    const b = readBattery();
    const nominal = b.batteries.reduce((s, x) => s + (x.voltage || 0) * (x.ah || 0) * (x.count || 0), 0);
    const usable = b.capacity_wh || (nominal * (b.usable_pct || 0)) / 100;
    if (!(usable > 0)) {
      el("batSummary").textContent = "Впиши вольти й ампер-години, і тут з'явиться розрахунок.";
      return;
    }
    const hours = (usable * battery.discharge_efficiency) / (300 + (b.idle_w || 0));
    el("batSummary").textContent =
      `За паспортом ${(nominal / 1000).toFixed(2)} кВт·год, корисних ${(usable / 1000).toFixed(2)} кВт·год. ` +
      `При навантаженні 300 Вт вистачить приблизно на ${hours.toFixed(1)} год.`;
  }

  /** Лише змінені поля: незаймані не записуємо. */
  function changedValues(scope) {
    const out = {};
    const known = Object.fromEntries(groups.flatMap((g) => g.fields).map((f) => [f.key, f]));
    scope.querySelectorAll("[data-setup-key]").forEach((i) => {
      if (i.value !== (known[i.dataset.setupKey].value ?? "")) out[i.dataset.setupKey] = i.value;
    });
    return out;
  }

  async function withButton(btn, fn) {
    btn.disabled = true;
    try { await fn(); } finally { btn.disabled = false; }
  }

  async function waitForServer() {
    await new Promise((r) => setTimeout(r, 4000));
    for (let i = 0; i < 45; i++) {
      try {
        if ((await fetch("/health")).ok) return true;
      } catch (_) {}
      await new Promise((r) => setTimeout(r, 1000));
    }
    return false;
  }

  async function save(restart) {
    try {
      const values = changedValues(el("setupBody"));
      const res = await call("PUT", "/settings", { values });
      if (!restart) {
        await render();
        status("setupMsg", res.changed.length ? "Збережено. Запрацює після перезапуску." : "Змін немає.", true);
        return;
      }
      status("setupMsg", "Перезапускаю…");
      await call("POST", "/restart");
      if (await waitForServer()) location.reload();
      else status("setupMsg", "Сервер ще не відповідає. Онови сторінку за хвилину.", false);
    } catch (e) {
      status("setupMsg", e.message, false);
    }
  }

  async function saveBattery() {
    try {
      const res = await call("PUT", "/battery", readBattery());
      status("batMsg", `Збережено: ${(res.effective_capacity_wh / 1000).toFixed(2)} кВт·год. Перезапуск не потрібен.`, true);
    } catch (e) {
      status("batMsg", e.message, false);
    }
  }

  async function render() {
    const [settings, bat] = await Promise.all([call("GET", "/settings"), call("GET", "/battery")]);
    groups = settings.groups;
    battery = bat;
    const nameField = groups.flatMap((g) => g.fields).find((f) => f.key === "SERVER_NAME");
    if (nameField) nameField.placeholder = settings.detected_server_name;
    el("setupBody").innerHTML =
      groups.map((g) => groupHtml(g) + (g.id === "dess" ? batteryHtml(bat) : "")).join("") +
      `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:12px">
        <button type="button" class="mini-btn" id="setupSaveRestart">Зберегти і перезапустити</button>
        <button type="button" class="mini-btn" id="setupSave">Лише зберегти</button>
      </div>
      <div class="k" id="setupMsg" aria-live="polite" style="margin-top:8px;font-size:13px"></div>`;
    updateSummary();
    return settings;
  }

  async function open() {
    closeModal("settingsModal");
    openModal("setupModal");
    el("setupBody").textContent = "Завантаження…";
    try {
      await render();
    } catch (e) {
      el("setupBody").textContent = e.message;
    }
  }

  el("setupBody").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button");
    if (!btn) return;
    if (btn.id === "setupSave") return withButton(btn, () => save(false));
    if (btn.id === "setupSaveRestart") return withButton(btn, () => save(true));
    if (btn.id === "batSave") return withButton(btn, saveBattery);
    if (btn.id === "batAdd") {
      const voltage = defaultVoltage(el("batChem").value, el("batSystem").value);
      el("batRows").insertAdjacentHTML("beforeend", batteryRowHtml({ name: "", voltage, ah: "", count: 1 }));
      return updateSummary();
    }
    if (btn.hasAttribute("data-b-remove")) {
      btn.closest(".setup-bat-row").remove();
      return updateSummary();
    }
    const service = btn.dataset.setupTest || btn.dataset.setupDetect;
    if (!service) return;
    const box = btn.closest("details");
    withButton(btn, async () => {
      status(`setupMsg-${service}`, "Перевіряю…");
      try {
        const kind = btn.dataset.setupTest ? "test" : "detect";
        const res = await call("POST", `/${kind}/${service}`, { values: changedValues(box) });
        for (const [k, v] of Object.entries(res.values || {})) box.querySelector(`[data-setup-key="${k}"]`).value = v;
        status(`setupMsg-${service}`, res.message, res.ok);
      } catch (e) {
        status(`setupMsg-${service}`, e.message, false);
      }
    });
  });
  el("setupBody").addEventListener("input", (ev) => {
    if (!ev.target.closest("#setupBattery")) return;
    if (ev.target.id === "batChem") el("batUsable").value = battery.chemistries[ev.target.value].usable_pct;
    updateSummary();
  });
  el("openSetupBtn").addEventListener("click", open);
  el("setupCloseBtn").addEventListener("click", () => closeModal("setupModal"));

  // Свіжа установка: одразу показуємо налаштування, щойно людина увійшла.
  const firstRun = setInterval(async () => {
    if (el("appRoot").classList.contains("hidden")) return;
    clearInterval(firstRun);
    try {
      if ((await call("GET", "/settings")).first_run) open();
    } catch (_) {}
  }, 1000);
})();
