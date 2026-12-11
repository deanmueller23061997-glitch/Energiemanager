/* Energiemanager – Dashboard-Karte. Wird von der Integration automatisch geladen. */
const ICON = { waermepumpe: "mdi:heat-pump-outline", wallbox: "mdi:ev-station", geraet: "mdi:power-socket-de", akku: "mdi:home-battery-outline" };
const TON = { sonne: "#f2a900", akku: "#1fa99a", netz: "#4f7cff", warnung: "#e5484d", neutral: "#8a8f98" };
const PREIS = { negativ: ["negativ", "#f2a900"], guenstig: ["günstig", "#4f7cff"], teuer: ["teuer", "#e5484d"], normal: ["normal", "#8a8f98"] };
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const kw = (w) => (w == null || isNaN(w) ? "—" : (Math.abs(w) / 1000).toLocaleString("de-DE", { minimumFractionDigits: 1, maximumFractionDigits: 1 }));

class EnergiemanagerCard extends HTMLElement {
  setConfig(config) {
    this._cfg = { entity: "sensor.energiemanager_status", automatik: "switch.energiemanager_automatik", ...config };
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
  }
  static getStubConfig() { return {}; }
  getCardSize() { return 7; }

  set hass(hass) {
    this._hass = hass;
    const st = hass.states[this._cfg.entity], au = hass.states[this._cfg.automatik];
    const key = st ? st.last_updated + (au ? au.state : "") : "leer";
    if (key === this._key) return;
    this._key = key;
    this._render(st, au);
  }

  _fluss(a) {
    // Pfade von den Quellen zum Haus; Punkte laufen in Flussrichtung, schneller bei mehr Leistung
    const L = [
      ["sonne", "M58 46 C 110 46, 130 92, 172 100", a.pv_w, "#f2a900"],
      ["netz", "M302 46 C 250 46, 230 92, 188 100", a.netz_w, a.netz_w > 0 ? "#e5484d" : "#4f7cff"],
    ];
    if (a.hat_akku) L.push(["akku", "M58 164 C 110 164, 130 118, 172 110", -(a.akku_w || 0), "#1fa99a"]);
    return L.map(([id, d, w, col]) => {
      const aktiv = w != null && Math.abs(w) > 30, dur = Math.max(0.8, 4 - Math.min(Math.abs(w || 0), 8000) / 2500);
      const kp = w < 0 ? 'keyPoints="1;0" keyTimes="0;1" calcMode="linear"' : "";
      const dots = aktiv ? [0, 1, 2].map((i) => `<circle r="2.6" fill="${col}"><animateMotion dur="${dur}s" begin="${(-i * dur) / 3}s" repeatCount="indefinite" ${kp} path="${d}"/></circle>`).join("") : "";
      return `<path d="${d}" class="bahn ${aktiv ? "" : "ruhe"}" style="--c:${col}"/>${dots}`;
    }).join("");
  }

  _knoten(x, y, titel, wert, zusatz, col, ring) {
    const r = 24, u = 2 * Math.PI * (r + 5);
    const bogen = ring != null ? `<circle cx="${x}" cy="${y}" r="${r + 5}" class="spur"/><circle cx="${x}" cy="${y}" r="${r + 5}" class="soc" stroke="${col}" stroke-dasharray="${(u * ring) / 100} ${u}" transform="rotate(-90 ${x} ${y})"/>` : "";
    return `${bogen}<circle cx="${x}" cy="${y}" r="${r}" class="knoten" style="--c:${col}"/>
      <text x="${x}" y="${y - 2}" class="wert">${wert}</text><text x="${x}" y="${y + 11}" class="einheit">kW</text>
      <text x="${x}" y="${y + r + (ring != null ? 22 : 16)}" class="titel">${titel}</text>${zusatz ? `<text x="${x}" y="${y + r + (ring != null ? 35 : 29)}" class="zusatz">${zusatz}</text>` : ""}`;
  }

  _render(st, au) {
    const root = this.shadowRoot;
    if (!st) { root.innerHTML = `<ha-card><div class="leer">Energiemanager nicht gefunden (${esc(this._cfg.entity)}). Bitte die Integration einrichten.</div></ha-card>`; return; }
    const a = st.attributes, ton = TON[a.ton] || TON.neutral, an = au ? au.state === "on" : true;
    const pm = PREIS[a.preismodus] || PREIS.normal;
    const netzText = a.netz_w > 30 ? "Bezug" : a.netz_w < -30 ? "Einspeisung" : "ruhig";
    const akkuText = !a.hat_akku ? "" : a.akku_w > 30 ? "lädt" : a.akku_w < -30 ? "entlädt" : "bereit";
    const geraete = (a.geraete || []).map((g) => `
      <div class="zeile">
        <ha-icon icon="${ICON[g.art] || "mdi:flash"}"></ha-icon>
        <div class="txt"><b>${esc(g.name)}</b><span>${esc(g.text)}</span></div>
        <span class="pille ${esc(g.zustand)}">${esc(g.etikett)}</span>
      </div>`).join("") || `<div class="zeile"><div class="txt"><span>Keine steuerbaren Geräte eingerichtet.</span></div></div>`;

    root.innerHTML = `<style>${CSS}</style><ha-card>
      <div class="kopf" style="--ton:${ton}">
        <div class="lampe"></div>
        <div class="titelblock"><h2>${esc(st.state)}</h2><p>${esc(a.status_text)}</p></div>
      </div>
      <div class="chips">
        ${a.hat_preis ? `<span class="chip" style="--c:${pm[1]}"><i></i>Börse ${a.preis_ct == null ? "—" : esc(a.preis_ct.toLocaleString("de-DE", { maximumFractionDigits: 1 }))} ct · ${pm[0]}</span>` : ""}
        ${a.probelauf ? `<span class="chip probe"><i></i>Probelauf – schaltet nichts</span>` : ""}
        ${a.haus_w != null ? `<span class="chip"><i style="background:var(--secondary-text-color)"></i>Haus ${kw(a.haus_w)} kW</span>` : ""}
      </div>
      <svg viewBox="0 0 360 215" class="fluss" role="img" aria-label="Energiefluss">
        <defs><pattern id="raster" width="12" height="12" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r=".7" class="punkt"/></pattern></defs>
        <rect width="360" height="215" fill="url(#raster)"/>
        ${this._fluss(a)}
        <rect x="160" y="82" width="40" height="40" rx="10" class="haus"/>
        <path d="M170 106 L180 96 L190 106 M173 104 V114 H187 V104" class="hausicon"/>
        ${this._knoten(34, 46, "Sonne", kw(a.pv_w), "", "#f2a900")}
        ${this._knoten(326, 46, "Netz", kw(a.netz_w), netzText, a.netz_w > 30 ? "#e5484d" : "#4f7cff")}
        ${a.hat_akku ? this._knoten(34, 164, "Akku", kw(a.akku_w), `${a.soc == null ? "—" : Math.round(a.soc)} % · ${akkuText}`, "#1fa99a", a.soc ?? 0) : ""}
      </svg>
      <div class="liste">${geraete}</div>
      <div class="fuss">
        <button class="schalter" role="switch" aria-checked="${an}" id="auto"><span></span>Automatik ${an ? "an" : "aus"}</button>
        <button class="link" id="geraete"><ha-icon icon="mdi:tune-variant"></ha-icon>Geräte</button>
      </div>
    </ha-card>`;
    root.getElementById("auto").onclick = () => this._hass.callService("switch", "toggle", { entity_id: this._cfg.automatik });
    root.getElementById("geraete").onclick = () => {
      history.pushState(null, "", "/config/integrations/integration/energiemanager");
      window.dispatchEvent(new CustomEvent("location-changed"));
    };
  }
}

const CSS = `
:host{--mono:ui-monospace,"SF Mono","JetBrains Mono",Menlo,Consolas,monospace}
ha-card{padding:18px 18px 12px;overflow:hidden;color:var(--primary-text-color)}
.leer{padding:8px;color:var(--secondary-text-color)}
.kopf{display:flex;gap:12px;align-items:flex-start}
.lampe{flex:none;width:10px;height:10px;margin-top:9px;border-radius:50%;background:var(--ton);box-shadow:0 0 0 4px color-mix(in srgb,var(--ton) 22%,transparent);animation:puls 2.4s ease-in-out infinite}
@keyframes puls{50%{box-shadow:0 0 0 7px color-mix(in srgb,var(--ton) 8%,transparent)}}
h2{margin:0;font-size:20px;line-height:1.25;font-weight:600;letter-spacing:-.01em}
.titelblock p{margin:4px 0 0;color:var(--secondary-text-color);font-size:14px;line-height:1.4}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:14px 0 4px}
.chip{display:inline-flex;align-items:center;gap:6px;font:500 12px/1 var(--mono);padding:6px 9px;border-radius:6px;border:1px solid var(--divider-color);color:var(--primary-text-color)}
.chip i{width:6px;height:6px;border-radius:50%;background:var(--c,#8a8f98)}
.chip.probe{border-style:dashed}.chip.probe i{background:#f2a900}
.fluss{width:100%;max-width:460px;height:auto;display:block;margin:2px auto}
.punkt{fill:var(--divider-color)}
.bahn{fill:none;stroke:var(--c);stroke-width:1.6;opacity:.55}.bahn.ruhe{stroke:var(--divider-color);stroke-dasharray:2 4;opacity:1}
.knoten{fill:var(--card-background-color,#fff);stroke:var(--c);stroke-width:1.6}
.spur{fill:none;stroke:var(--divider-color);stroke-width:3}.soc{fill:none;stroke-width:3;stroke-linecap:round}
.wert{font:600 13px var(--mono);text-anchor:middle;fill:var(--primary-text-color)}
.einheit{font:9px var(--mono);text-anchor:middle;fill:var(--secondary-text-color)}
.titel{font-size:12px;font-weight:600;text-anchor:middle;fill:var(--primary-text-color)}
.zusatz{font:10px var(--mono);text-anchor:middle;fill:var(--secondary-text-color)}
.haus{fill:var(--card-background-color,#fff);stroke:var(--primary-text-color);stroke-width:1.4}
.hausicon{fill:none;stroke:var(--primary-text-color);stroke-width:1.6;stroke-linejoin:round;stroke-linecap:round}
.liste{border-top:1px solid var(--divider-color);margin-top:4px}
.zeile{display:grid;grid-template-columns:28px minmax(0,1fr) auto;gap:12px;align-items:center;padding:11px 0;border-bottom:1px solid var(--divider-color)}
.zeile ha-icon{color:var(--secondary-text-color);--mdc-icon-size:22px}
.txt{display:grid;min-width:0}.txt b{font-weight:600;font-size:14px}.txt span{font-size:13px;color:var(--secondary-text-color);line-height:1.35}
.pille{font:500 11px/1 var(--mono);padding:5px 8px;border-radius:5px;border:1px solid var(--divider-color);color:var(--secondary-text-color);white-space:nowrap}
.pille.an{border-color:#f2a900;color:#b07a00;background:color-mix(in srgb,#f2a900 12%,transparent)}
.pille.netz{border-color:#4f7cff;color:#3559c7;background:color-mix(in srgb,#4f7cff 12%,transparent)}
.fuss{display:flex;justify-content:space-between;align-items:center;padding-top:12px}
button{font:inherit;color:inherit;background:none;border:0;cursor:pointer;min-height:40px;display:inline-flex;align-items:center;gap:10px;font-size:14px;font-weight:500;padding:0 4px;border-radius:8px}
button:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
.schalter span{width:36px;height:20px;border-radius:10px;background:var(--divider-color);position:relative;transition:background .2s}
.schalter span::after{content:"";position:absolute;top:3px;left:3px;width:14px;height:14px;border-radius:50%;background:#fff;transition:left .2s}
.schalter[aria-checked=true] span{background:#1fa99a}.schalter[aria-checked=true] span::after{left:19px}
.link{color:var(--primary-color)}.link ha-icon{--mdc-icon-size:18px}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}animateMotion{display:none}}
`;

customElements.define("energiemanager-card", EnergiemanagerCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "energiemanager-card", name: "Energiemanager", description: "Status, Energiefluss und Geräte des Energiemanagers", preview: true });
