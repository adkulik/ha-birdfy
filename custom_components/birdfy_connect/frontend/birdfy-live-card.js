/*
 * Birdfy live card for Home Assistant (custom:birdfy-live-card).
 *
 * Shows the last visit photo with a play button. On play it asks the Birdfy
 * integration how this camera streams:
 *  - "relay": Home Assistant plays it with its own camera stream;
 *  - "agora": the card joins the Agora channel with the Agora Web SDK, like
 *    the Birdfy web app (my.birdfy.com) does;
 *  - "vicohome": cameras on the VicoHome (Addx) cloud, like the Bamboo Mini.
 *    The card talks WebRTC to the camera through VicoHome's signaling server.
 *    Based on the work of MBB1996 (ha-birdfy PR #10); the data channel packet
 *    format follows the MIT-licensed VicoCam by eddieb999-sudo
 *    (https://github.com/eddieb999-sudo/vicocam).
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
const RELAY_PICTURE_TIMEOUT_MS = 15000;
// Agora / VicoHome: how long to wait for the first decoded frame.
const PICTURE_TIMEOUT_MS = 20000;
// Agora: how long joining its channel may take. Without this a blocked connection
// (firewall, VPN, ad blocker) would show "Connecting…" forever.
const JOIN_TIMEOUT_MS = 30000;

// Can this browser decode H.265 (HEVC) over WebRTC? Many Birdfy/Netvue
// cameras can be set to H.265, which Firefox (and often Edge) can't play.
function browserPlaysH265() {
  try {
    const caps = RTCRtpReceiver.getCapabilities && RTCRtpReceiver.getCapabilities("video");
    return Boolean(caps && caps.codecs.some((c) => /h265|hevc/i.test(c.mimeType)));
  } catch (e) {
    return false;
  }
}

const H265_HINT =
  "If the camera is set to H.265, this browser can't play it: switch the camera to H.264 " +
  "(Birdfy app or my.birdfy.com → camera settings → video encoding) or use Chrome.";

// The hint is added only where it can be the reason.
function withCodecHint(message) {
  return browserPlaysH265() ? message : `${message} ${H265_HINT}`;
}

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

// --- VicoHome (Addx) WebRTC ---

const b64json = (obj) =>
  btoa(String.fromCharCode(...new TextEncoder().encode(JSON.stringify(obj))));
const unb64json = (value) =>
  JSON.parse(new TextDecoder().decode(Uint8Array.from(atob(value), (c) => c.charCodeAt(0))));

function vicoSignalingUrl(t) {
  const url = new URL(t.signalServer);
  if (
    url.protocol !== "wss:" ||
    !(url.hostname.endsWith(".smartvideogo.com") || url.hostname.endsWith(".vicohome.io")) ||
    url.username || url.password || url.search || url.hash
  ) {
    throw new Error("Unexpected signaling server");
  }
  for (const key of ["groupId", "id", "traceId", "time", "sign"]) {
    if (!t[key]) throw new Error(`Incomplete live ticket (${key})`);
  }
  const auth = new URLSearchParams(`sign=${t.sign}`);
  if (!auth.get("sign") || !auth.get("accessToken")) {
    throw new Error("Live ticket has no signaling authorization");
  }
  url.pathname = `/${encodeURIComponent(t.groupId)}/viewer/${encodeURIComponent(t.id)}`;
  url.search = new URLSearchParams({
    traceId: t.traceId,
    time: String(t.time),
    sign: auth.get("sign"),
    accessToken: auth.get("accessToken"),
    name: "a4x",
  }).toString();
  return url.toString();
}

// The camera hangs up on the browser's default offer. Keep only the H.264
// configurations the Birdfy web app offers (packetization mode 1) with their
// RTX, plus AV1 and the repair codecs.
const VICO_H264_PROFILES = new Set(["42001f", "42e01f", "4d001f", "f4001f"]);
const VICO_OTHER_CODECS = new Set(["av1", "red", "ulpfec", "flexfec-03"]);

function vicoFilterOffer(sdp) {
  const lines = sdp.split(/\r?\n/);
  const start = lines.findIndex((l) => l.startsWith("m=video "));
  if (start < 0) throw new Error("No video in the offer");
  let end = lines.findIndex((l, i) => i > start && l.startsWith("m="));
  if (end < 0) end = lines.length;
  const section = lines.slice(start, end);
  const codecs = new Map();
  const fmtp = new Map();
  for (const line of section) {
    let m = line.match(/^a=rtpmap:(\d+) ([^/]+)\//i);
    if (m) codecs.set(m[1], m[2].toLowerCase());
    m = line.match(/^a=fmtp:(\d+) (.+)$/i);
    if (m) {
      fmtp.set(m[1], new Map(m[2].split(";").map((p) => {
        const i = p.indexOf("=");
        return i < 0 ? [p.trim(), ""] : [p.slice(0, i).trim().toLowerCase(), p.slice(i + 1).trim().toLowerCase()];
      })));
    }
  }
  const header = section[0].split(/\s+/);
  const ids = header.slice(3);
  const keep = new Set();
  for (const id of ids) {
    const name = codecs.get(id);
    const params = fmtp.get(id);
    if (name === "h264" && params?.get("packetization-mode") === "1" &&
        VICO_H264_PROFILES.has(params.get("profile-level-id"))) keep.add(id);
    else if (VICO_OTHER_CODECS.has(name)) keep.add(id);
  }
  if (![...keep].some((id) => codecs.get(id) === "h264")) {
    throw new Error("This browser offers no H.264 profile the camera accepts");
  }
  for (const id of ids) {
    if (codecs.get(id) === "rtx" && keep.has(fmtp.get(id)?.get("apt"))) keep.add(id);
  }
  const body = section.slice(1).filter((l) => {
    const m = l.match(/^a=(?:rtpmap|fmtp|rtcp-fb):(\d+)(?:\s|$)/);
    return !m || keep.has(m[1]);
  });
  return [
    ...lines.slice(0, start),
    [...header.slice(0, 3), ...ids.filter((id) => keep.has(id))].join(" "),
    ...body,
    ...lines.slice(end),
  ].join("\r\n");
}

function vicoPacket(obj, seq) {
  const body = new TextEncoder().encode(JSON.stringify(obj));
  const buf = new Uint8Array(12 + body.length);
  buf.set([0xab, 0xcd, 0x18, 0]);
  const view = new DataView(buf.buffer);
  view.setUint16(4, seq & 0xffff);
  view.setUint16(10, body.length);
  buf.set(body, 12);
  return buf.buffer;
}

// Candidate type and protocol only (never the address), for diagnostics.
function vicoCandKind(c) {
  const text = String(c?.candidate || "");
  const typ = (text.match(/ typ (\w+)/) || [])[1] || "?";
  const proto = (text.split(" ")[2] || "?").toLowerCase();
  return `${typ}/${proto}`;
}

function vicoCount(list) {
  const out = {};
  for (const c of list) out[vicoCandKind(c)] = (out[vicoCandKind(c)] || 0) + 1;
  return out;
}

class VicoSession {
  constructor(ticket, video, { audio, onFail }) {
    this.t = ticket;
    this.video = video;
    this.audio = audio;
    this.onFail = onFail;
    this.closed = false;
    this.seq = 0;
    this.pendingLocal = [];
    this.pendingRemote = [];
    this.offerSent = false;
    this.remoteSet = false;
    this.chain = Promise.resolve();
    this.timers = [];
    this.t0 = Date.now();
  }

  // Diagnostics for the browser console: event names, message types, field
  // names and codes only; never tokens, SDP, candidates or addresses.
  log(event, info) {
    const secs = ((Date.now() - this.t0) / 1000).toFixed(1);
    console.info(`[Birdfy VicoHome] +${secs}s ${event}`, info === undefined ? "" : JSON.stringify(info));
  }

  fail(message) {
    if (this.closed) return;
    this.close();
    this.onFail(message);
  }

  async start() {
    const t = this.t;
    const url = vicoSignalingUrl(t);
    // The ticket gives each TURN server's IP address next to its URL. Offer
    // both: the host name in the URL may not resolve on every network.
    const iceServers = [];
    for (const s of t.iceServer || []) {
      const urls = [].concat(s.url || s.urls || []).map(String);
      const entry = { username: s.username, credential: s.credential };
      const ip = typeof s.ipAddress === "string" && /^\d{1,3}(\.\d{1,3}){3}$/.test(s.ipAddress) ? s.ipAddress : null;
      const withIp = ip
        ? urls.map((u) => u.replace(/^(turns?|stuns?):(\[[^\]]+\]|[^:?]+)/, `$1:${ip}`)).filter((u) => !urls.includes(u))
        : [];
      // Also try TURN over TCP, for networks that block UDP to the relay.
      const tcp = urls
        .filter((u) => /^turn:/.test(u) && !u.includes("transport="))
        .map((u) => `${u}?transport=tcp`);
      iceServers.push({ ...entry, urls: [...urls, ...withIp, ...tcp] });
      this.ipVariants = (this.ipVariants || 0) + withIp.length;
    }
    if (!iceServers.length) throw new Error("Live ticket has no ICE servers");
    this.sid = `web-${t.id}-${Date.now()}`;

    // The camera expects an audio sender like the Birdfy web app's; send
    // silence instead of opening the microphone.
    const Ctx = window.AudioContext || window.webkitAudioContext;
    this.ctx = new Ctx();
    const dest = this.ctx.createMediaStreamDestination();
    const src = this.ctx.createConstantSource();
    src.offset.value = 0;
    src.connect(dest);
    src.start();
    const silence = dest.stream.getAudioTracks()[0];
    this.ctx.resume().catch(() => {});

    this.log("start", {
      iceServers: iceServers.flatMap((s) => s.urls).map(
        (u) => `${u.split(":")[0]}${u.includes("transport=") ? "?" + u.split("transport=")[1] : ""}`
      ),
      ipVariants: this.ipVariants || 0,
      ticketFields: Object.keys(t).sort(),
    });
    this.localCands = [];
    const pc = (this.pc = new RTCPeerConnection({ iceServers }));
    const audio = pc.addTransceiver("audio", { direction: "sendrecv" });
    await audio.sender.replaceTrack(silence);
    const video = pc.addTransceiver("video", { direction: "recvonly" });
    const wanted = ["video/h264", "video/rtx", "video/av1", "video/red", "video/ulpfec", "video/flexfec-03"];
    const caps = (RTCRtpReceiver.getCapabilities("video")?.codecs || []).filter((c) =>
      wanted.includes(c.mimeType.toLowerCase())
    );
    const rank = (c) => {
      const m = c.mimeType.toLowerCase();
      return m === "video/h264" || m === "video/rtx" ? 0 : wanted.indexOf(m);
    };
    try {
      video.setCodecPreferences(caps.sort((a, b) => rank(a) - rank(b)));
    } catch (e) {
      /* the SDP filter below still applies */
    }

    const stream = new MediaStream();
    this.video.srcObject = stream;
    this.video.muted = !this.audio;
    pc.ontrack = (e) => {
      this.log("track", { kind: e.track.kind });
      stream.addTrack(e.track);
      this.video.play().catch(() => {});
    };
    pc.onicecandidate = (e) => {
      if (!e.candidate) {
        this.log("local candidates gathered", vicoCount(this.localCands));
        return;
      }
      const c = e.candidate.toJSON();
      this.localCands.push(c);
      if (this.remoteSet) this.sendCandidate(c, "local candidate sent");
    };
    const seenErrors = new Set();
    pc.onicecandidateerror = (e) => {
      const info = {
        code: e.errorCode,
        text: String(e.errorText || "").slice(0, 80),
        server: String(e.url || "").split(":")[0],
        byIp: Boolean(e.url && /:(\d{1,3}\.){3}\d{1,3}/.test(e.url)),
        tcp: String(e.url || "").includes("transport=tcp"),
      };
      const key = JSON.stringify(info);
      if (seenErrors.has(key)) return; // once per kind, not per network interface
      seenErrors.add(key);
      this.log("candidate error", info);
    };
    pc.onicegatheringstatechange = () => this.log("gathering", { state: pc.iceGatheringState });
    pc.oniceconnectionstatechange = () => this.log("ice", { state: pc.iceConnectionState });
    pc.onconnectionstatechange = () => {
      this.log("peer connection", { state: pc.connectionState });
      if (pc.connectionState === "connected") this.logSelectedPair();
      if (pc.connectionState === "failed") this.fail("The connection to the camera failed");
    };

    const dc = (this.dc = pc.createDataChannel("webDataChannel"));
    dc.binaryType = "arraybuffer";
    const dcSend = (action, extra = {}) => {
      if (this.closed || dc.readyState !== "open") return;
      dc.send(vicoPacket({
        action,
        requestID: `${Date.now()}-${Math.floor(Math.random() * 900 + 100)}`,
        connectionID: "web",
        timeStamp: Math.floor(Date.now() / 1000),
        ...extra,
      }, ++this.seq));
    };
    dc.onmessage = (e) => this.log("data channel reply", {
      bytes: typeof e.data === "string" ? e.data.length : e.data.byteLength,
    });
    dc.onclose = () => this.log("data channel closed");
    dc.onopen = () => {
      this.log("data channel open");
      this.timers.push(setTimeout(() => dcSend("dataChannelConnected", { channelID: 1 }), 400));
      this.timers.push(setTimeout(
        () => dcSend("startLive", { targetId: String(t.groupId), size: "640x360", resolution: "auto" }),
        800
      ));
    };

    // Start gathering candidates now, so the offer can carry them when the
    // camera joins (some cameras don't handle trickled candidates well).
    this.offerReady = this.prepareOffer();
    this.offerReady.catch(() => {}); // reported when the offer is sent

    const ws = (this.ws = new WebSocket(url));
    ws.onopen = () => this.log("signaling open; waiting for the camera (PEER_IN)");
    ws.onmessage = (e) => {
      if (typeof e.data !== "string") return;
      this.chain = this.chain
        .then(() => this.onSignal(e.data))
        .catch((err) => this.fail(`Signaling failed: ${err.message || err.name}`));
    };
    ws.onerror = () => {
      this.log("signaling error");
      this.fail("Could not reach the VicoHome signaling server");
    };
    ws.onclose = (e) => {
      this.log("signaling closed", { code: e.code, clean: e.wasClean, reason: Boolean(e.reason), live: Boolean(this.video.videoWidth) });
      if (!this.closed && !this.video.videoWidth) this.fail(`The signaling server closed the connection (${e.code})`);
    };
  }

  send(type, payload) {
    if (this.closed || this.ws?.readyState !== WebSocket.OPEN) return;
    const msg = {
      messageType: type,
      recipientClientId: String(this.t.groupId),
      senderClientId: String(this.t.id),
      sessionId: this.sid,
      mode: "vicoo",
      messagePayload: b64json(payload),
    };
    if (type === "SDP_OFFER") {
      msg.resolution = "auto";
      msg.viewerType = "netvue_web_sdk";
    }
    this.ws.send(JSON.stringify(msg));
  }

  async onSignal(raw) {
    if (this.closed) return;
    let msg;
    try {
      msg = JSON.parse(raw);
    } catch (e) {
      return;
    }
    if (!msg || typeof msg !== "object") return;
    const type = msg.messageType;
    const word = (v) => (typeof v === "string" && /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(v) ? v : undefined);
    const code = (v) => (typeof v === "number" ? v : undefined);
    this.log("received", {
      messageType: word(type),
      method: word(msg.method),
      code: code(msg.code) ?? code(msg.status) ?? code(msg.result),
      keys: Object.keys(msg).map(word).filter(Boolean),
    });
    if (type === "PEER_IN") {
      let peer = {};
      try {
        peer = typeof msg.messagePayload === "string" ? unb64json(msg.messagePayload) || {} : {};
      } catch (e) {
        /* presence without payload */
      }
      const camera = String(this.t.groupId);
      const ids = [peer.clientId, peer.peerId, peer.id, peer.serialNumber, peer.senderClientId]
        .filter((v) => v !== undefined && v !== null)
        .map(String);
      const match = String(msg.senderClientId ?? "") === camera || ids.includes(camera);
      this.log("peer in", { cameraMatch: match, payloadKeys: Object.keys(peer).map(word).filter(Boolean) });
      if (match && !this.offerStarted) {
        await this.sendOffer();
      } else if (match && this.offerSent && !this.remoteSet && (this.resends || 0) < 3) {
        // The camera left and came back before answering: offer again.
        this.resends = (this.resends || 0) + 1;
        this.sendPlainOffer("offer re-sent", { attempt: this.resends });
      }
      return;
    }
    if (typeof msg.messagePayload !== "string") return;
    if (type === "ICE_CANDIDATE") {
      const cand = unb64json(msg.messagePayload);
      this.log("remote candidate", { kind: vicoCandKind(cand) });
      if (this.remoteSet) await this.pc.addIceCandidate(cand).catch(() => {});
      else this.pendingRemote.push(cand);
    } else if (type === "SDP_ANSWER" && this.pc.signalingState === "have-local-offer") {
      const answer = unb64json(msg.messagePayload);
      await this.pc.setRemoteDescription({ type: "answer", sdp: answer.sdp });
      this.log("answer accepted");
      this.remoteSet = true;
      for (const c of this.pendingRemote) await this.pc.addIceCandidate(c).catch(() => {});
      this.pendingRemote = [];
      // Only now send our candidates: the camera never answers when they
      // arrive together with the offer.
      for (const c of this.localCands) this.sendCandidate(c);
      this.log("candidates sent after answer", vicoCount(this.sentCands));
      this.startKeepAlive();
    }
  }

  async prepareOffer() {
    const offer = await this.pc.createOffer();
    await this.pc.setLocalDescription({ type: "offer", sdp: vicoFilterOffer(offer.sdp) });
  }

  async sendOffer() {
    this.offerStarted = true;
    await this.offerReady;
    if (this.closed) return;
    this.offerSent = true;
    this.sendPlainOffer("offer sent");
  }

  // The offer goes out without candidates; they follow after the camera's
  // answer (see onSignal).
  sendPlainOffer(event, extra = {}) {
    const sdp = this.pc.localDescription.sdp
      .split(/\r?\n/)
      .filter((l) => !l.startsWith("a=candidate:") && l !== "a=end-of-candidates")
      .join("\r\n");
    this.send("SDP_OFFER", { type: "offer", sdp });
    this.log(event, { ...extra, gathered: vicoCount(this.localCands) });
  }

  // Send a few candidates of each kind: all host, up to 2 server-reflexive
  // and 2 relay (the first ones gathered). A long list makes the camera give up.
  sendCandidate(c, event) {
    this.sentCands = this.sentCands || [];
    const kind = vicoCandKind(c);
    const typ = kind.split("/")[0];
    const limit = { srflx: 2, relay: 2 }[typ];
    if (limit !== undefined && this.sentCands.filter((x) => vicoCandKind(x).startsWith(typ + "/")).length >= limit) return;
    this.sentCands.push(c);
    this.send("ICE_CANDIDATE", c);
    if (event) this.log(event, { kind });
  }

  // The Birdfy web app repeats a candidate every signalPingInterval seconds
  // as a keep-alive while the session runs; do the same.
  startKeepAlive() {
    const every = Number(this.t.signalPingInterval);
    if (this.keepAlive || !Number.isFinite(every) || every < 1 || every > 60) return;
    this.keepAlive = setInterval(() => {
      if (this.sentCands?.[0]) this.send("ICE_CANDIDATE", this.sentCands[0]);
    }, every * 1000);
    this.log("keep-alive", { seconds: every });
  }

  async logSelectedPair() {
    try {
      const stats = await this.pc.getStats();
      let pair;
      stats.forEach((r) => {
        if (r.type === "candidate-pair" && r.nominated && r.state === "succeeded") pair = r;
      });
      if (!pair) return;
      const kind = (id) => {
        const c = stats.get(id);
        return c ? `${c.candidateType}/${c.protocol}` : "?";
      };
      this.log("selected pair", { local: kind(pair.localCandidateId), remote: kind(pair.remoteCandidateId) });
    } catch (e) {
      /* stats are optional */
    }
  }

  close() {
    if (this.closed) return;
    this.log("closing");
    this.closed = true;
    clearInterval(this.keepAlive);
    this.timers.forEach(clearTimeout);
    for (const close of [() => this.dc?.close(), () => this.pc?.close(), () => this.ws?.close(), () => this.ctx?.close()]) {
      try {
        close();
      } catch (e) {
        /* already closed */
      }
    }
    this.video.srcObject = null;
  }
}

// ---- Visual card editors -------------------------------------------------
// Both cards get a form in the dashboard card editor (ha-form with
// selectors), so nobody has to write YAML. Labels follow the user's language.

const BIRDFY_EDITOR_LABELS = {
  en: {
    entity: "Camera",
    audio: "Play the camera's sound",
    show_preview: "Show the last visit photo before starting",
    title: "Title (optional)",
    per_species: "Photos per species",
    interval: "Seconds per photo",
  },
  hu: {
    entity: "Kamera",
    audio: "A kamera hangjának lejátszása",
    show_preview: "Az utolsó látogatás fotójának mutatása indítás előtt",
    title: "Cím (nem kötelező)",
    per_species: "Fotók száma fajonként",
    interval: "Egy fotó ideje (másodperc)",
  },
  de: {
    entity: "Kamera",
    audio: "Ton der Kamera abspielen",
    show_preview: "Letztes Besuchsfoto vor dem Start anzeigen",
    title: "Titel (optional)",
    per_species: "Fotos pro Art",
    interval: "Sekunden pro Foto",
  },
};

const BIRDFY_CAMERA_SELECTOR = { entity: { domain: "camera", integration: "birdfy_connect" } };

const BIRDFY_EDITOR_SCHEMAS = {
  live: [
    { name: "entity", required: true, selector: BIRDFY_CAMERA_SELECTOR },
    { name: "audio", selector: { boolean: {} } },
    { name: "show_preview", selector: { boolean: {} } },
  ],
  visits: [
    { name: "entity", required: true, selector: BIRDFY_CAMERA_SELECTOR },
    { name: "title", selector: { text: {} } },
    {
      name: "per_species",
      selector: { number: { min: 1, max: 50, step: 1, mode: "box" } },
    },
    {
      name: "interval",
      selector: { number: { min: 1, max: 120, step: 1, mode: "slider", unit_of_measurement: "s" } },
    },
  ],
};

const BIRDFY_EDITOR_DEFAULTS = {
  live: { audio: false, show_preview: true },
  visits: { per_species: 5, interval: 4 },
};

class BirdfyCardEditor extends HTMLElement {
  constructor(kind) {
    super();
    this._kind = kind;
  }

  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _label(name) {
    const lang = String((this._hass && this._hass.language) || "en").split("-")[0];
    const labels = BIRDFY_EDITOR_LABELS[lang] || BIRDFY_EDITOR_LABELS.en;
    return labels[name] || BIRDFY_EDITOR_LABELS.en[name] || name;
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._form) {
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => this._label(schema.name);
      this._form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const value = { ...ev.detail.value };
        // Keep the YAML short: drop empty and default values.
        const defaults = BIRDFY_EDITOR_DEFAULTS[this._kind];
        for (const key of Object.keys(value)) {
          if (value[key] === "" || value[key] === undefined || value[key] === null) delete value[key];
          else if (key in defaults && value[key] === defaults[key]) delete value[key];
        }
        this._config = value;
        this.dispatchEvent(
          new CustomEvent("config-changed", { detail: { config: value }, bubbles: true, composed: true })
        );
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    this._form.schema = BIRDFY_EDITOR_SCHEMAS[this._kind];
    this._form.data = { ...BIRDFY_EDITOR_DEFAULTS[this._kind], ...this._config };
  }
}

class BirdfyLiveCardEditor extends BirdfyCardEditor {
  constructor() {
    super("live");
  }
}

class BirdfyVisitsCardEditor extends BirdfyCardEditor {
  constructor() {
    super("visits");
  }
}

// Register a custom element, and once more when Home Assistant has started. Before
// 2026.11 it can load this file before its app, which then swaps the element
// registry for its own: cards registered until then "don't exist" (#79).
function defineElement(tag, elementClass) {
  const define = () => customElements.get(tag) || customElements.define(tag, elementClass);
  define();
  customElements.whenDefined("home-assistant").then(define);
}

defineElement("birdfy-live-card-editor", BirdfyLiveCardEditor);
defineElement("birdfy-visits-card-editor", BirdfyVisitsCardEditor);

class BirdfyLiveCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity || !String(config.entity).startsWith("camera.")) {
      throw new Error("Set 'entity' to a Birdfy live view camera");
    }
    this._config = { show_preview: true, ...config };
    // idle | connecting | relay | agora | vicohome | ended
    this._mode = "idle";
    this._live = false;
    this._shown = false;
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

  static getConfigElement() {
    return document.createElement("birdfy-live-card-editor");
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
        .placeholder { position: relative; width: 100%; aspect-ratio: 16 / 9;
          background: var(--secondary-background-color, #222); color: var(--secondary-text-color, #aaa);
          font-size: 13px; }
        .placeholder span { position: absolute; left: 12px; bottom: 10px; display: flex;
          align-items: center; gap: 6px; }
        .placeholder ha-icon { --mdc-icon-size: 18px; }
        .overlay { position: absolute; inset: 0; display: flex; align-items: center;
          justify-content: center; pointer-events: none; }
        button { pointer-events: auto; border: none; border-radius: 50%; width: 56px; height: 56px;
          background: rgba(0,0,0,.55); color: #fff; font-size: 26px; cursor: pointer; }
        .stop { position: absolute; top: 8px; right: 8px; width: 36px; height: 36px; font-size: 16px; }
        .badge { position: absolute; top: 10px; left: 10px; display: none; align-items: center; gap: 6px;
          padding: 3px 8px; border-radius: 4px; background: #d32f2f; color: #fff;
          font: 600 12px/1.4 sans-serif; letter-spacing: .05em; pointer-events: none; }
        .badge.on { display: flex; }
        .badge::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: #fff;
          animation: blink 1.6s ease-in-out infinite; }
        .msg { position: absolute; left: 8px; right: 8px; bottom: 8px; color: #fff; font-size: 13px;
          background: rgba(0,0,0,.75); border-radius: 6px; padding: 6px 8px; display: none; }
        .msg.on { display: block; }
        .spin { display: flex; flex-direction: column; align-items: center; gap: 10px; color: #fff;
          font-size: 13px; background: rgba(0,0,0,.55); padding: 14px 18px; border-radius: 10px; }
        .spin::before { content: ""; width: 28px; height: 28px; border-radius: 50%;
          border: 3px solid rgba(255,255,255,.3); border-top-color: #fff; animation: rot 0.9s linear infinite; }
        .ended { display: flex; flex-direction: column; align-items: center; gap: 8px; color: #fff;
          font-size: 13px; background: rgba(0,0,0,.55); padding: 12px 16px; border-radius: 10px; }
        .ended button { width: 44px; height: 44px; font-size: 22px; background: rgba(255,255,255,.15); }
        @keyframes rot { to { transform: rotate(360deg); } }
        @keyframes blink { 50% { opacity: .25; } }
      </style>
      <ha-card>
        <div class="stage">
          <div class="inner"></div>
          <div class="video"></div>
          <div class="overlay"></div>
          <div class="badge">LIVE</div>
          <div class="msg"></div>
        </div>
      </ha-card>`;
    this._innerHost = this._root.querySelector(".inner");
    this._videoEl = this._root.querySelector(".video");
    this._overlay = this._root.querySelector(".overlay");
    this._badge = this._root.querySelector(".badge");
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
    if (!live && !this._config.show_preview) {
      this._inner = undefined;
      const ph = document.createElement("div");
      ph.className = "placeholder";
      ph.innerHTML = `<span><ha-icon icon="mdi:video-off-outline"></ha-icon>Live view off</span>`;
      this._innerHost.replaceChildren(ph);
    } else {
      const card = await this._pictureCard(live);
      this._innerHost.replaceChildren(card);
      this._inner = card;
    }
    this._innerHost.style.display = "";
    this._videoEl.classList.remove("on");
  }

  // The stream is really playing: hide the photo, show the LIVE badge.
  _setLive(showVideo = true) {
    if (showVideo) {
      this._innerHost.style.display = "none";
      this._videoEl.classList.add("on");
    }
    this._live = true;
    this._render();
  }

  _render() {
    if (!this._root || !this._hass) return;
    const mode = this._mode;
    this._badge.classList.toggle("on", this._live);
    if (mode === "idle" || mode === "ended") {
      if (!this._shown) {
        this._shown = true;
        this._showPicture(false);
      }
      this._overlay.innerHTML = mode === "ended"
        ? `<div class="ended"><button class="play" title="Restart live view">↻</button><span>${this._endLabel}</span></div>`
        : `<button class="play" title="Start live view">▶</button>`;
      this._overlay.querySelector(".play").onclick = () => this._start();
    } else if (mode === "connecting" || !this._live) {
      this._overlay.innerHTML = `<div class="spin">Connecting…</div>`;
    } else {
      this._overlay.innerHTML = `<button class="stop" title="Stop">■</button>`;
      this._overlay.querySelector(".stop").onclick = () => this._stop();
    }
  }

  _message(text) {
    this._msg.textContent = text || "";
    this._msg.classList.toggle("on", Boolean(text));
  }

  async _start(retry = false) {
    this._retried = retry;
    this._message("");
    this._mode = "connecting";
    this._live = false;
    const run = (this._run = {}); // stopping, or starting again, ends this one
    this._render();
    try {
      const info = await this._hass.callWS({
        type: "birdfy_connect/live_session",
        entity_id: this._config.entity,
      });
      if (this._run !== run) return; // stopped meanwhile
      if (info.mode === "agora") {
        await this._startAgora(info);
      } else if (info.mode === "vicohome") {
        await this._startVicohome(info);
      } else {
        this._mode = "relay";
        this._shown = false;
        await this._showPicture(true);
        this._watchRelay();
      }
      if (this._run !== run) return;
      this._render();
      clearTimeout(this._timer);
      this._timer = setTimeout(
        () => this._end("Live view stopped after 10 minutes to save the battery.", "Stopped"),
        MAX_SESSION_MS
      );
    } catch (err) {
      // Stopped while connecting (another tab or page, say): not a failure, though
      // the join then ends with an error ("WS_ABORT: LEAVE").
      if (this._run !== run) return;
      await this._end(`Live view failed: ${(err && (err.message || err.code)) || err}`);
    }
  }

  // Home Assistant's player gives no event when the picture arrives, so look
  // for a playing <video> inside it. LIVE shows only once frames come; with no
  // picture after 15 s, retry once, then report it.
  _watchRelay() {
    const started = Date.now();
    const deepVideos = (root, out = []) => {
      if (!root) return out;
      root.querySelectorAll("video").forEach((v) => out.push(v));
      root.querySelectorAll("*").forEach((e) => e.shadowRoot && deepVideos(e.shadowRoot, out));
      return out;
    };
    clearInterval(this._relayWatch);
    this._relayWatch = setInterval(() => {
      if (this._mode !== "relay") return clearInterval(this._relayWatch);
      const host = this._inner && (this._inner.shadowRoot || this._inner);
      if (deepVideos(host).some((v) => v.videoWidth > 0 && v.readyState >= 2)) {
        clearInterval(this._relayWatch);
        this._setLive(false);
      } else if (Date.now() - started > RELAY_PICTURE_TIMEOUT_MS) {
        clearInterval(this._relayWatch);
        if (!this._retried) {
          this._teardown().then(() => {
            this._mode = "idle";
            this._start(true);
          });
        } else {
          this._end(withCodecHint("The camera sent no picture. Try again in a moment."), "Couldn't connect");
        }
      }
    }, 500);
  }

  async _startAgora(info) {
    const run = this._run;
    const AgoraRTC = await loadAgora();
    if (this._run !== run) return; // stopped meanwhile
    let joined = false;
    let reason = "";
    const client = AgoraRTC.createClient({ mode: "rtc", codec: "h264" });
    this._client = client;
    this._mode = "agora";
    client.on("user-published", async (user, mediaType) => {
      if (this._client !== client) return;
      if (mediaType === "audio" && !this._config.audio) return;
      await client.subscribe(user, mediaType);
      if (mediaType === "video" && user.videoTrack) {
        user.videoTrack.play(this._videoEl, { fit: "contain" });
        this._watchPicture(() => this._client === client);
      } else if (mediaType === "audio" && user.audioTrack) {
        user.audioTrack.play();
      }
    });
    client.on("user-left", () => {
      if (this._client === client) this._end("The camera ended the live view.");
    });
    client.on("connection-state-change", (state, previous, why) => {
      if (why) reason = String(why);
      // While joining, join() itself reports what went wrong.
      if (state === "DISCONNECTED" && joined && this._client === client) {
        this._end(`The live view was interrupted${reason ? ` (${reason})` : ""}.`);
      }
    });
    let timer;
    try {
      await Promise.race([
        client.join(info.app_id, info.channel, info.token || null, null),
        new Promise((resolve, reject) => {
          timer = setTimeout(() => reject(new Error(
            `no connection to the video service (Agora) within ${JOIN_TIMEOUT_MS / 1000} seconds` +
            `${reason ? ` (${reason})` : ""}. A firewall, VPN or ad blocker may be blocking it; try another browser or network.`
          )), JOIN_TIMEOUT_MS);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
    joined = true;
    if (this._run !== run) return;
    clearTimeout(this._connectTimer);
    this._connectTimer = setTimeout(() => {
      if (this._client === client && !this._live) {
        this._end(withCodecHint("The camera sent no picture."), "Couldn't connect");
      }
    }, PICTURE_TIMEOUT_MS + 10000);
  }

  // LIVE shows only once a frame is really decoded (a joined stream can stay
  // black, e.g. H.265 in a browser that can't play it).
  _watchPicture(stillActive) {
    const started = Date.now();
    clearInterval(this._pictureWatch);
    this._pictureWatch = setInterval(() => {
      if (!stillActive()) return clearInterval(this._pictureWatch);
      const v = this._videoEl && this._videoEl.querySelector("video");
      if (v && v.videoWidth > 0 && v.readyState >= 2) {
        clearInterval(this._pictureWatch);
        this._setLive();
      } else if (Date.now() - started > PICTURE_TIMEOUT_MS) {
        clearInterval(this._pictureWatch);
        this._end(withCodecHint("The camera's video couldn't be played."), "Couldn't connect");
      }
    }, 500);
  }

  async _startVicohome(info) {
    const video = document.createElement("video");
    video.autoplay = true;
    video.playsInline = true;
    video.style.cssText = "width:100%;height:100%;object-fit:contain;display:block";
    this._mode = "vicohome";
    const session = new VicoSession(info.ticket, video, {
      audio: Boolean(this._config.audio),
      onFail: (message) => {
        if (this._vico !== session) return;
        this._end(this._live ? `The live view was interrupted: ${message}` : withCodecHint(`Live view failed: ${message}`));
      },
    });
    this._vico = session;
    // Show the video once the first frame is decoded.
    video.addEventListener("loadeddata", () => {
      if (this._vico === session) this._setLive();
    });
    this._videoEl.replaceChildren(video);
    this._connectTimer = setTimeout(() => {
      if (this._vico === session && !video.videoWidth) session.fail("The camera did not send video (timeout)");
    }, 45000);
    await session.start();
  }

  // Stop because of an error or interruption: show what happened and a restart button.
  async _end(message, label) {
    this._endLabel = label || (this._live ? "Disconnected" : "Couldn't connect");
    await this._teardown();
    this._mode = "ended";
    this._render();
    this._message(message);
  }

  // Stop on request (stop button, page hidden, card removed).
  async _stop() {
    const wasActive = this._mode !== "idle" && this._mode !== "ended";
    await this._teardown();
    if (wasActive || this._mode === "ended") {
      this._mode = "idle";
      this._message("");
      this._render();
    }
  }

  async _teardown() {
    this._run = undefined;
    clearTimeout(this._timer);
    clearTimeout(this._connectTimer);
    clearInterval(this._relayWatch);
    clearInterval(this._pictureWatch);
    const vico = this._vico;
    this._vico = undefined;
    if (vico) vico.close();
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
    if (this._live || this._mode === "relay") {
      // Back to the photo (or placeholder) after a live session.
      this._shown = false;
    }
    this._live = false;
  }
}

if (!customElements.get("birdfy-live-card")) {
  defineElement("birdfy-live-card", BirdfyLiveCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-live-card",
    name: "Birdfy live view",
    description: "Live view of a Birdfy camera, including cameras that stream over Agora or VicoHome.",
    preview: false,
  });
}

// --- Birdfy visits card: a slideshow of today's visit photos ---
//
//   type: custom:birdfy-visits-card
//   entity: camera.feeder_live_view
//   per_species: 5   # newest photos per species (default 5)
//   interval: 4      # seconds per photo (default 4)
//
// The list comes from the integration (birdfy_connect/visits). Each photo is
// loaded once through Home Assistant's signed /api/birdfy_connect/photo/...
// link, which redirects to a fresh Birdfy link; nothing is stored.

const VISITS_REFRESH_MS = 60000;

class BirdfyVisitsCard extends HTMLElement {
  setConfig(config) {
    if (!config || !config.entity || !String(config.entity).startsWith("camera.")) {
      throw new Error("Set 'entity' to a Birdfy live view camera");
    }
    const per = Number(config.per_species ?? 5);
    const secs = Number(config.interval ?? 4);
    this._config = {
      ...config,
      per_species: Number.isFinite(per) && per >= 1 ? Math.min(Math.floor(per), 50) : 5,
      interval: Number.isFinite(secs) && secs >= 1 ? Math.min(secs, 120) : 4,
    };
    this._key = "";
    if (this._root) this._refresh();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._root) this._build();
    if (first) this._refresh();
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

  static getConfigElement() {
    return document.createElement("birdfy-visits-card-editor");
  }

  connectedCallback() {
    this._onVisibility = () => (document.hidden ? this._pause() : this._play());
    document.addEventListener("visibilitychange", this._onVisibility);
    this._poll = setInterval(() => this._refresh(), VISITS_REFRESH_MS);
    if (this._hass && this._root) this._refresh();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._onVisibility);
    clearInterval(this._poll);
    this._pause();
  }

  _build() {
    this._root = this.attachShadow({ mode: "open" });
    this._root.innerHTML = `
      <style>
        ha-card { overflow: hidden; }
        .stage { position: relative; aspect-ratio: 16 / 9; background: var(--secondary-background-color, #222); }
        .stage img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover;
          opacity: 0; transition: opacity .4s ease; }
        .stage img.on { opacity: 1; }
        .empty { position: absolute; inset: 0; display: flex; align-items: center; justify-content: center;
          color: var(--secondary-text-color); font-size: 14px; text-align: center; padding: 16px; }
        .caption { display: flex; align-items: baseline; gap: 8px; padding: 10px 16px 12px; }
        .name { font-weight: 600; font-size: 16px; color: var(--primary-text-color); }
        .time { color: var(--secondary-text-color); font-size: 13px; }
        .count { margin-left: auto; color: var(--secondary-text-color); font-size: 12px; }
        .title { padding: 12px 16px 0; font-size: 14px; color: var(--secondary-text-color); }
        [hidden] { display: none !important; }
      </style>
      <ha-card>
        <div class="title" hidden></div>
        <div class="stage"><div class="empty">Loading today's visitors…</div></div>
        <div class="caption" hidden><span class="name"></span><span class="time"></span><span class="count"></span></div>
      </ha-card>`;
    this._stage = this._root.querySelector(".stage");
    this._empty = this._root.querySelector(".empty");
    this._caption = this._root.querySelector(".caption");
    this._title = this._root.querySelector(".title");
    this._images = new Map(); // visit id -> loaded <img>
  }

  async _refresh() {
    if (!this._hass || !this._root || this._loading) return;
    this._loading = true;
    try {
      const res = await this._hass.callWS({ type: "birdfy_connect/visits", entity_id: this._config.entity });
      const per = {};
      const list = res.visits.filter((v) => {
        const key = v.species_en || v.species || "?";
        per[key] = (per[key] || 0) + 1;
        return per[key] <= this._config.per_species;
      });
      const key = list.map((v) => v.id).join(",");
      if (key !== this._key) {
        this._key = key;
        await this._load(list, res.photo_path);
      }
    } catch (err) {
      this._showEmpty(`Couldn't load the visits: ${(err && (err.message || err.code)) || err}`);
    } finally {
      this._loading = false;
    }
    if (this._config.title) {
      this._title.textContent = this._config.title;
      this._title.hidden = false;
    } else this._title.hidden = true;
  }

  async _load(list, photoPath) {
    const keep = new Set(list.map((v) => v.id));
    for (const [id, img] of this._images) {
      if (!keep.has(id)) {
        img.remove();
        this._images.delete(id);
      }
    }
    for (const v of list) {
      if (this._images.has(v.id)) continue;
      const img = document.createElement("img");
      img.alt = v.species || "Bird";
      img.decoding = "async";
      this._images.set(v.id, img);
      try {
        // A signed link: an <img> can't send the login token itself.
        const signed = await this._hass.callWS({
          type: "auth/sign_path",
          path: photoPath + encodeURIComponent(v.id),
          expires: 300,
        });
        img.src = signed.path;
        this._stage.append(img);
      } catch (e) {
        this._images.delete(v.id);
      }
    }
    this._list = list.filter((v) => this._images.has(v.id));
    this._index = 0;
    if (!this._list.length) {
      this._pause();
      this._showEmpty("No bird visits yet today.");
      return;
    }
    this._empty.hidden = true;
    this._show();
    this._play();
  }

  _showEmpty(text) {
    this._empty.textContent = text;
    this._empty.hidden = false;
    this._caption.hidden = true;
    for (const img of this._images.values()) img.classList.remove("on");
  }

  _show() {
    const v = this._list[this._index];
    if (!v) return;
    for (const [id, img] of this._images) img.classList.toggle("on", id === v.id);
    const when = new Date(v.time);
    this._root.querySelector(".name").textContent = v.species || "Bird";
    this._root.querySelector(".time").textContent = when.toLocaleTimeString(this._hass.locale?.language || undefined, {
      hour: "2-digit",
      minute: "2-digit",
    });
    this._root.querySelector(".count").textContent = this._list.length > 1 ? `${this._index + 1}/${this._list.length}` : "";
    this._caption.hidden = false;
  }

  _play() {
    this._pause();
    if (!this._list || this._list.length < 2 || document.hidden) return;
    this._timer = setInterval(() => {
      this._index = (this._index + 1) % this._list.length;
      this._show();
    }, this._config.interval * 1000);
  }

  _pause() {
    clearInterval(this._timer);
    this._timer = undefined;
  }
}

if (!customElements.get("birdfy-visits-card")) {
  defineElement("birdfy-visits-card", BirdfyVisitsCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-visits-card",
    name: "Birdfy visits",
    description: "Slideshow of today's bird visit photos, newest first, with species and time.",
    preview: false,
  });
}
