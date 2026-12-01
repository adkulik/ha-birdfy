/*
 * Birdfy live card for Home Assistant (custom:birdfy-live-card).
 *
 * Shows the last visit photo with a play button. On play it asks the Birdfy
 * integration how this camera streams:
 *  - "relay": Home Assistant plays it with its own camera stream;
 *  - "agora": the card joins the Agora channel with the Agora Web SDK, like
 *    the Birdfy web app (my.birdfy.com) does.
 * Live sessions stop after 10 minutes, when the card is closed, or when the
 * page is hidden, to save the camera battery.
 *
 *   type: custom:birdfy-live-card
 *   entity: camera.feeder_live_view
 *   audio: false        # optional: also play the camera's sound
 */

const AGORA_SDK_URL =
  "https://cdn.jsdelivr.net/npm/agora-rtc-sdk-ng@4.24.10/AgoraRTC_N-production.js";
const MAX_SESSION_MS = 10 * 60 * 1000;

let agoraSdk;
function loadAgora() {
  if (window.AgoraRTC) return Promise.resolve(window.AgoraRTC);
  if (!agoraSdk) {
    agoraSdk = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = AGORA_SDK_URL;
      script.async = true;
      script.onload = () => {
        const sdk = window.AgoraRTC;
        if (!sdk) return reject(new Error("Agora SDK did not load"));
        try {
          sdk.setLogLevel(3); // warnings and errors only
          if (sdk.disableLogUpload) sdk.disableLogUpload();
        } catch (e) {
          /* older SDKs */
        }
        resolve(sdk);
      };
      script.onerror = () => {
        agoraSdk = undefined;
        reject(new Error("Could not load the Agora SDK"));
      };
      document.head.appendChild(script);
    });
  }
  return agoraSdk;
}

class BirdfyLiveCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity || !String(config.entity).startsWith("camera.")) {
      throw new Error("Set 'entity' to a Birdfy live view camera");
    }
    this._config = config;
    this._mode = "idle"; // idle | connecting | relay | agora
    if (this._root) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._root) this._build();
    if (this._inner) this._inner.hass = hass;
  }

  getCardSize() {
    return 5;
  }

  static getStubConfig(hass) {
    const camera = Object.keys(hass.states).find(
      (id) => id.startsWith("camera.") && hass.states[id].attributes.live_mode !== undefined
    ) || Object.keys(hass.states).find((id) => id.startsWith("camera."));
    return { entity: camera || "camera.feeder_live_view" };
  }

  connectedCallback() {
    this._onVisibility = () => {
      if (document.hidden) this._stop();
    };
    document.addEventListener("visibilitychange", this._onVisibility);
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._onVisibility);
    this._stop();
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    this._root.innerHTML = `
      <style>
        ha-card { overflow: hidden; position: relative; }
        .stage { position: relative; background: #000; }
        .video { width: 100%; aspect-ratio: 16 / 9; display: none; }
        .video.on { display: block; }
        .overlay { position: absolute; inset: 0; display: flex; align-items: center;
          justify-content: center; pointer-events: none; }
        button { pointer-events: auto; border: none; border-radius: 50%; width: 56px; height: 56px;
          background: rgba(0,0,0,.55); color: #fff; font-size: 26px; cursor: pointer; }
        .stop { position: absolute; top: 8px; right: 8px; width: 36px; height: 36px; font-size: 16px; }
        .msg { position: absolute; left: 8px; right: 8px; bottom: 8px; color: #fff; font-size: 13px;
          background: rgba(0,0,0,.6); border-radius: 6px; padding: 6px 8px; display: none; }
        .msg.on { display: block; }
        .spin { color: #fff; font-size: 14px; background: rgba(0,0,0,.55); padding: 8px 12px;
          border-radius: 8px; }
      </style>
      <ha-card>
        <div class="stage">
          <div class="inner"></div>
          <div class="video"></div>
          <div class="overlay"></div>
          <div class="msg"></div>
        </div>
      </ha-card>`;
    this._innerHost = this._root.querySelector(".inner");
    this._videoEl = this._root.querySelector(".video");
    this._overlay = this._root.querySelector(".overlay");
    this._msg = this._root.querySelector(".msg");
    this._render();
  }

  async _pictureCard(live) {
    const helpers = await window.loadCardHelpers();
    const card = await helpers.createCardElement({
      type: "picture-entity",
      entity: this._config.entity,
      camera_view: live ? "live" : "auto",
      show_name: false,
      show_state: false,
      tap_action: { action: "none" },
    });
    card.hass = this._hass;
    return card;
  }

  async _showPicture(live) {
    const card = await this._pictureCard(live);
    this._innerHost.replaceChildren(card);
    this._inner = card;
    this._innerHost.style.display = "";
    this._videoEl.classList.remove("on");
  }

  _render() {
    if (!this._root || !this._hass) return;
    const mode = this._mode;
    if (mode === "idle") {
      this._showPicture(false);
      this._overlay.innerHTML = `<button class="play" title="Live">▶</button>`;
      this._overlay.querySelector(".play").onclick = () => this._start();
    } else if (mode === "connecting") {
      this._overlay.innerHTML = `<span class="spin">Connecting…</span>`;
    } else {
      this._overlay.innerHTML = `<button class="stop" title="Stop">■</button>`;
      this._overlay.querySelector(".stop").onclick = () => this._stop();
    }
  }

  _message(text) {
    this._msg.textContent = text || "";
    this._msg.classList.toggle("on", Boolean(text));
  }

  async _start() {
    this._message("");
    this._mode = "connecting";
    this._render();
    try {
      const info = await this._hass.callWS({
        type: "birdfy_connect/live_session",
        entity_id: this._config.entity,
      });
      if (this._mode !== "connecting") return; // stopped meanwhile
      if (info.mode === "agora") {
        await this._startAgora(info);
      } else {
        this._mode = "relay";
        await this._showPicture(true);
      }
      this._render();
      clearTimeout(this._timer);
      this._timer = setTimeout(() => this._stop(), MAX_SESSION_MS);
    } catch (err) {
      await this._stop();
      this._message(`Live view failed: ${(err && (err.message || err.code)) || err}`);
    }
  }

  async _startAgora(info) {
    const AgoraRTC = await loadAgora();
    const client = AgoraRTC.createClient({ mode: "rtc", codec: "h264" });
    this._client = client;
    this._mode = "agora";
    client.on("user-published", async (user, mediaType) => {
      if (this._client !== client) return;
      if (mediaType === "audio" && !this._config.audio) return;
      await client.subscribe(user, mediaType);
      if (mediaType === "video" && user.videoTrack) {
        this._innerHost.style.display = "none";
        this._videoEl.classList.add("on");
        user.videoTrack.play(this._videoEl, { fit: "contain" });
      } else if (mediaType === "audio" && user.audioTrack) {
        user.audioTrack.play();
      }
    });
    client.on("user-left", () => {
      if (this._client === client) this._stop().then(() => this._message("The camera ended the live view."));
    });
    client.on("connection-state-change", (state) => {
      if (state === "DISCONNECTED" && this._client === client) this._stop();
    });
    await client.join(info.app_id, info.channel, info.token || null, null);
  }

  async _stop() {
    clearTimeout(this._timer);
    const client = this._client;
    this._client = undefined;
    if (client) {
      try {
        await client.leave();
      } catch (e) {
        /* already gone */
      }
    }
    this._videoEl && this._videoEl.replaceChildren();
    if (this._mode !== "idle") {
      this._mode = "idle";
      this._render();
    }
  }
}

if (!customElements.get("birdfy-live-card")) {
  customElements.define("birdfy-live-card", BirdfyLiveCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-live-card",
    name: "Birdfy live view",
    description: "Live view of a Birdfy camera, including cameras that stream over Agora.",
    preview: false,
  });
}
