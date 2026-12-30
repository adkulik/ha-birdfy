/*
 * Birdfy gallery card for Home Assistant: the photos and videos the integration
 * saved (Configure → Photos / Videos), for one camera or all cameras, filtered by
 * month, day and species. A photo or video can be saved to the Collection, which
 * the limits never delete (birdfy_connect/gallery and birdfy_connect/collection).
 *
 *   type: custom:birdfy-gallery-card
 *   entity: camera.feeder_live_view   # optional: one camera (default: all)
 *   media_type: both                  # photo, video or both
 *   rows: 2                           # rows of thumbnails per page
 *   thumbnail_size: medium            # small, medium or large
 *   show_motion: true                 # saved motion events
 *   show_animals: true                # saved animal visits
 *   collection_only: false            # only the Collection
 *   video_playback: buffered          # buffered (whole clip first) or streaming
 */

const GALLERY_REFRESH_MS = 5 * 60 * 1000;
const GALLERY_BUFFER_LIMIT = 128 * 1024 * 1024;
const GALLERY_MOTION = "@motion";
const GALLERY_UNIDENTIFIED = "@bird";

const GALLERY_LABELS = {
  en: {
    title: "Bird gallery",
    photos: "Photos",
    videos: "Videos",
    all_cameras: "All cameras",
    camera_picker: "Camera",
    all_months: "All months",
    month_picker: "Month",
    all_dates: "All days",
    date_picker: "Day",
    all_species: "All species",
    species_picker: "Species",
    motion: "Motion",
    unidentified: "Unidentified bird",
    animal: "Animal",
    collection: "Collection",
    refresh: "Refresh",
    loading: "Loading…",
    showing_photos: "{from}–{to} of {total} photos",
    showing_videos: "{from}–{to} of {total} videos",
    none_photos: "No saved photos match.",
    none_videos: "No saved videos match.",
    nothing_saved_photos: "No photos saved yet. Turn on saving in the integration's options under Photos.",
    nothing_saved_videos: "No videos saved yet. Turn on saving in the integration's options under Videos.",
    empty_collection: "Nothing in your Collection yet. Open a photo or video and select Save to Collection.",
    unavailable: "Some saved files can't be shown: their storage isn't answering.",
    error: "Couldn't load the gallery: {error}",
    previous: "Previous",
    next: "Next",
    page: "Page {page} of {pages}",
    close: "Close",
    older: "Previous item",
    newer: "Next item",
    in_collection: "In your Collection",
    save: "Save to Collection",
    remove: "Remove from Collection",
    saving: "Saving…",
    removing: "Removing…",
    saved: "Saved to your Collection.",
    removed: "Removed from your Collection.",
    removed_waiting: "Removed from your Collection. It's deleted once the time has been checked against Birdfy.",
    removed_not_deleted: "Removed from your Collection, but it couldn't be deleted yet: the storage isn't answering. The limits delete it later.",
    confirm_age_photo: "This photo is older than your {days} day limit, so it will be permanently deleted. Remove it from the Collection?",
    confirm_age_video: "This video is older than your {days} day limit, so it will be permanently deleted. Remove it from the Collection?",
    confirm_space_photo: "Your photos are over their {limit} GB limit and this is one of the oldest, so it will be permanently deleted. Remove it from the Collection?",
    confirm_space_video: "Your videos are over their {limit} GB limit and this is one of the oldest, so it will be permanently deleted. Remove it from the Collection?",
    confirm_yes: "Remove and delete",
    confirm_no: "Keep in Collection",
    error_storage_unavailable: "The storage isn't answering. Nothing changed.",
    error_unauthorized: "Only an administrator can delete saved media. Nothing changed.",
    error_already_exists: "A file with that name is already there. Nothing changed.",
    error_move_in_progress: "Saved files are being moved. Try again when it's done.",
    error_not_found: "That file is no longer there.",
    error_other: "That didn't work. Nothing changed.",
    loading_video: "Loading video… {progress}",
    video_too_large: "This video is too large to load first. Choose Streaming in the card's settings.",
    open_failed: "It couldn't be opened. Close it and try again.",
    editor_title: "Title",
    editor_entity: "Camera (empty for all)",
    editor_media: "Show",
    media_both: "Photos and videos",
    media_photo: "Photos",
    media_video: "Videos",
    editor_rows: "Rows per page",
    editor_size: "Thumbnail size",
    size_small: "Small",
    size_medium: "Medium",
    size_large: "Large",
    editor_motion: "Show motion events",
    editor_animals: "Show animal visits",
    editor_collection: "Only the Collection",
    editor_playback: "Video playback",
    playback_buffered: "Load the whole video first",
    playback_streaming: "Streaming",
  },
  de: {
    title: "Vogelgalerie",
    photos: "Fotos",
    videos: "Videos",
    all_cameras: "Alle Kameras",
    camera_picker: "Kamera",
    all_months: "Alle Monate",
    month_picker: "Monat",
    all_dates: "Alle Tage",
    date_picker: "Tag",
    all_species: "Alle Arten",
    species_picker: "Art",
    motion: "Bewegung",
    unidentified: "Nicht erkannter Vogel",
    animal: "Tier",
    collection: "Sammlung",
    refresh: "Aktualisieren",
    loading: "Wird geladen…",
    showing_photos: "{from}–{to} von {total} Fotos",
    showing_videos: "{from}–{to} von {total} Videos",
    none_photos: "Keine passenden gespeicherten Fotos.",
    none_videos: "Keine passenden gespeicherten Videos.",
    nothing_saved_photos: "Noch keine Fotos gespeichert. Das Speichern lässt sich in den Optionen der Integration unter Fotos einschalten.",
    nothing_saved_videos: "Noch keine Videos gespeichert. Das Speichern lässt sich in den Optionen der Integration unter Videos einschalten.",
    empty_collection: "Noch nichts in der Sammlung. Öffne ein Foto oder Video und wähle „In Sammlung speichern“.",
    unavailable: "Einige gespeicherte Dateien können nicht angezeigt werden: Ihr Speicher antwortet nicht.",
    error: "Die Galerie konnte nicht geladen werden: {error}",
    previous: "Zurück",
    next: "Weiter",
    page: "Seite {page} von {pages}",
    close: "Schließen",
    older: "Vorheriges",
    newer: "Nächstes",
    in_collection: "In deiner Sammlung",
    save: "In Sammlung speichern",
    remove: "Aus Sammlung entfernen",
    saving: "Wird gespeichert…",
    removing: "Wird entfernt…",
    saved: "In deiner Sammlung gespeichert.",
    removed: "Aus deiner Sammlung entfernt.",
    removed_waiting: "Aus deiner Sammlung entfernt. Gelöscht wird es, sobald die Uhrzeit mit Birdfy abgeglichen ist.",
    removed_not_deleted: "Aus deiner Sammlung entfernt, aber noch nicht gelöscht: Der Speicher antwortet nicht. Es wird später automatisch gelöscht.",
    confirm_age_photo: "Dieses Foto ist älter als deine Grenze von {days} Tagen und wird daher endgültig gelöscht. Aus der Sammlung entfernen?",
    confirm_age_video: "Dieses Video ist älter als deine Grenze von {days} Tagen und wird daher endgültig gelöscht. Aus der Sammlung entfernen?",
    confirm_space_photo: "Deine Fotos überschreiten ihre Grenze von {limit} GB, und dieses gehört zu den ältesten, daher wird es endgültig gelöscht. Aus der Sammlung entfernen?",
    confirm_space_video: "Deine Videos überschreiten ihre Grenze von {limit} GB, und dieses gehört zu den ältesten, daher wird es endgültig gelöscht. Aus der Sammlung entfernen?",
    confirm_yes: "Entfernen und löschen",
    confirm_no: "In Sammlung behalten",
    error_storage_unavailable: "Der Speicher antwortet nicht. Nichts wurde geändert.",
    error_unauthorized: "Nur ein Administrator kann gespeicherte Medien löschen. Nichts wurde geändert.",
    error_already_exists: "Dort gibt es schon eine Datei mit diesem Namen. Nichts wurde geändert.",
    error_move_in_progress: "Gespeicherte Dateien werden gerade verschoben. Versuche es danach noch einmal.",
    error_not_found: "Diese Datei gibt es nicht mehr.",
    error_other: "Das hat nicht geklappt. Nichts wurde geändert.",
    loading_video: "Video wird geladen… {progress}",
    video_too_large: "Dieses Video ist zu groß, um es vorab zu laden. Wähle Streaming in den Einstellungen der Karte.",
    open_failed: "Es konnte nicht geöffnet werden. Schließe es und versuche es noch einmal.",
    editor_title: "Titel",
    editor_entity: "Kamera (leer für alle)",
    editor_media: "Anzeigen",
    media_both: "Fotos und Videos",
    media_photo: "Fotos",
    media_video: "Videos",
    editor_rows: "Zeilen pro Seite",
    editor_size: "Vorschaugröße",
    size_small: "Klein",
    size_medium: "Mittel",
    size_large: "Groß",
    editor_motion: "Bewegungsereignisse anzeigen",
    editor_animals: "Tierbesuche anzeigen",
    editor_collection: "Nur die Sammlung",
    editor_playback: "Videowiedergabe",
    playback_buffered: "Ganzes Video zuerst laden",
    playback_streaming: "Streaming",
  },
  hu: {
    title: "Madárgaléria",
    photos: "Fotók",
    videos: "Videók",
    all_cameras: "Minden kamera",
    camera_picker: "Kamera",
    all_months: "Minden hónap",
    month_picker: "Hónap",
    all_dates: "Minden nap",
    date_picker: "Nap",
    all_species: "Minden faj",
    species_picker: "Faj",
    motion: "Mozgás",
    unidentified: "Nem azonosított madár",
    animal: "Állat",
    collection: "Gyűjtemény",
    refresh: "Frissítés",
    loading: "Betöltés…",
    showing_photos: "{from}–{to} / {total} fotó",
    showing_videos: "{from}–{to} / {total} videó",
    none_photos: "Nincs a szűrésnek megfelelő mentett fotó.",
    none_videos: "Nincs a szűrésnek megfelelő mentett videó.",
    nothing_saved_photos: "Még nincs mentett fotó. A mentést az integráció beállításaiban, a Fotók oldalon lehet bekapcsolni.",
    nothing_saved_videos: "Még nincs mentett videó. A mentést az integráció beállításaiban, a Videók oldalon lehet bekapcsolni.",
    empty_collection: "A gyűjtemény még üres. Nyiss meg egy fotót vagy videót, és válaszd a „Mentés a gyűjteménybe” lehetőséget.",
    unavailable: "Néhány mentett fájl nem jeleníthető meg, mert a tárhely nem válaszol.",
    error: "A galéria nem tölthető be: {error}",
    previous: "Előző",
    next: "Következő",
    page: "{page}. oldal / {pages}",
    close: "Bezárás",
    older: "Előző elem",
    newer: "Következő elem",
    in_collection: "A gyűjteményedben",
    save: "Mentés a gyűjteménybe",
    remove: "Eltávolítás a gyűjteményből",
    saving: "Mentés…",
    removing: "Eltávolítás…",
    saved: "Elmentve a gyűjteményedbe.",
    removed: "Eltávolítva a gyűjteményedből.",
    removed_waiting: "Eltávolítva a gyűjteményedből. Akkor törlődik, ha a pontos idő egyeztetve lett a Birdfyvel.",
    removed_not_deleted: "Eltávolítva a gyűjteményedből, de még nem törlődött, mert a tárhely nem válaszol. A korlátok később törlik.",
    confirm_age_photo: "Ez a fotó régebbi a(z) {days} napos határnál, ezért véglegesen törlődik. Eltávolítod a gyűjteményből?",
    confirm_age_video: "Ez a videó régebbi a(z) {days} napos határnál, ezért véglegesen törlődik. Eltávolítod a gyűjteményből?",
    confirm_space_photo: "A fotók túllépik a(z) {limit} GB-os határt, és ez az egyik legrégebbi, ezért véglegesen törlődik. Eltávolítod a gyűjteményből?",
    confirm_space_video: "A videók túllépik a(z) {limit} GB-os határt, és ez az egyik legrégebbi, ezért véglegesen törlődik. Eltávolítod a gyűjteményből?",
    confirm_yes: "Eltávolítás és törlés",
    confirm_no: "Maradjon a gyűjteményben",
    error_storage_unavailable: "A tárhely nem válaszol. Semmi sem változott.",
    error_unauthorized: "Mentett felvételt csak rendszergazda törölhet. Semmi sem változott.",
    error_already_exists: "Ilyen nevű fájl már van ott. Semmi sem változott.",
    error_move_in_progress: "A mentett fájlok áthelyezése folyamatban van. Próbáld újra, ha befejeződött.",
    error_not_found: "Ez a fájl már nincs meg.",
    error_other: "Ez nem sikerült. Semmi sem változott.",
    loading_video: "Videó betöltése… {progress}",
    video_too_large: "Ez a videó túl nagy az előzetes betöltéshez. Válaszd a „Folyamatos lejátszás” lehetőséget a kártya beállításaiban.",
    open_failed: "Nem sikerült megnyitni. Zárd be, és próbáld újra.",
    editor_title: "Cím",
    editor_entity: "Kamera (üresen hagyva mind)",
    editor_media: "Megjelenítés",
    media_both: "Fotók és videók",
    media_photo: "Fotók",
    media_video: "Videók",
    editor_rows: "Sorok oldalanként",
    editor_size: "Bélyegkép mérete",
    size_small: "Kicsi",
    size_medium: "Közepes",
    size_large: "Nagy",
    editor_motion: "Mozgásesemények megjelenítése",
    editor_animals: "Állatlátogatások megjelenítése",
    editor_collection: "Csak a gyűjtemény",
    editor_playback: "Videólejátszás",
    playback_buffered: "Előbb a teljes videó betöltése",
    playback_streaming: "Folyamatos lejátszás",
  },
};

const GALLERY_DEFAULTS = {
  media_type: "both",
  rows: 2,
  thumbnail_size: "medium",
  show_motion: true,
  show_animals: true,
  collection_only: false,
  video_playback: "buffered",
};
const GALLERY_SIZES = { small: 128, medium: 180, large: 240 };

function galleryLanguage(hass) {
  return String((hass && (hass.locale?.language || hass.language)) || "en");
}

function galleryLabel(hass, key, vars = {}) {
  const labels = GALLERY_LABELS[galleryLanguage(hass).split("-")[0]] || GALLERY_LABELS.en;
  const text = labels[key] ?? GALLERY_LABELS.en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (_, name) => String(vars[name] ?? ""));
}

function galleryNode(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function galleryIcon(icon) {
  const element = document.createElement("ha-icon");
  element.setAttribute("icon", icon);
  return element;
}

const GALLERY_STYLE = `
  :host { display: block; }
  [hidden] { display: none !important; }
  ha-card { padding: 16px; box-sizing: border-box; overflow: hidden; color: var(--primary-text-color); }
  .header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  h2 { font-size: 20px; font-weight: 600; margin: 0; line-height: 1.25; color: var(--primary-text-color); }
  .muted { color: var(--secondary-text-color); font-size: 13px; line-height: 1.45; }
  button, select { font: inherit; font-size: 14px; color: var(--primary-text-color); cursor: pointer;
    background: var(--secondary-background-color, var(--card-background-color));
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 10px; }
  button:disabled { opacity: 0.4; cursor: default; }
  button:focus-visible, select:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  button:hover:not(:disabled) { border-color: var(--primary-color); }
  ha-icon { --mdc-icon-size: 18px; }
  .tabs { display: flex; gap: 4px; padding: 3px; border-radius: 10px; border: 1px solid var(--divider-color);
    background: var(--secondary-background-color, var(--card-background-color)); }
  .tabs button { border: 0; background: transparent; font-weight: 600; }
  .tabs button[aria-selected="true"] { background: var(--primary-color); color: var(--text-primary-color, #fff); }
  .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin: 12px 0; }
  .toolbar button { display: inline-flex; gap: 6px; align-items: center; }
  .toolbar button[aria-pressed="true"] { background: var(--primary-color); color: var(--text-primary-color, #fff);
    border-color: var(--primary-color); }
  .status { margin-bottom: 10px; }
  .grid { display: grid; grid-template-columns: repeat(var(--columns, 3), minmax(0, 1fr)); gap: 10px; }
  .tile { padding: 0; border-radius: 12px; overflow: hidden; text-align: left; display: flex; flex-direction: column;
    min-width: 0; background: var(--card-background-color); }
  .thumb { position: relative; width: 100%; aspect-ratio: 16 / 10; display: grid; place-items: center;
    background: var(--secondary-background-color); overflow: hidden; }
  .thumb img { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: cover; }
  .play, .star { position: absolute; z-index: 1; display: grid; place-items: center; border-radius: 50%;
    background: rgba(12, 22, 29, 0.72); color: #fff; }
  .play { width: 40px; height: 40px; }
  .play ha-icon { --mdc-icon-size: 24px; }
  .star { top: 6px; left: 6px; width: 26px; height: 26px; color: #ffd54f; }
  .caption { padding: 8px 10px; display: grid; gap: 2px; }
  .caption strong { font-size: 13px; line-height: 1.3; overflow-wrap: anywhere; }
  .caption span { font-size: 12px; color: var(--secondary-text-color); }
  .pager { display: flex; justify-content: center; align-items: center; gap: 12px; margin-top: 14px; font-size: 13px; }
  .pager button { display: inline-flex; align-items: center; gap: 2px; }
  dialog { border: 1px solid var(--divider-color); border-radius: 16px; padding: 12px; max-width: 96vw; max-height: 94vh;
    box-sizing: border-box; background: var(--card-background-color); color: var(--primary-text-color); overflow-y: auto; }
  dialog::backdrop { background: rgba(0, 0, 0, 0.85); }
  .media img, .media video { display: block; max-width: 92vw; max-height: 76vh; object-fit: contain; margin: auto;
    border-radius: 6px; }
  .media .muted { display: grid; place-items: center; width: min(640px, 88vw); aspect-ratio: 16 / 9; margin: auto;
    text-align: center; }
  .viewer { display: grid; grid-template-columns: 40px minmax(0, 1fr) 40px; align-items: center; gap: 8px; margin-top: 10px; }
  .viewer button, .close { display: grid; place-items: center; padding: 8px; }
  .detail { text-align: center; font-size: 14px; overflow-wrap: anywhere; }
  .close { position: absolute; right: 18px; top: 18px; z-index: 2; color: #fff; background: rgba(17, 17, 17, 0.8); }
  .actions { display: flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: 8px; margin-top: 8px; }
  .actions > button { display: inline-flex; gap: 6px; align-items: center; }
  .confirm { display: grid; gap: 8px; justify-items: center; text-align: center; max-width: 560px; font-size: 14px; }
  .confirm div { display: flex; gap: 8px; flex-wrap: wrap; justify-content: center; }
  .confirm .yes { color: var(--error-color, #db4437); }
`;

class BirdfyGalleryCard extends HTMLElement {
  static getConfigElement() {
    return document.createElement("birdfy-gallery-card-editor");
  }

  static getStubConfig() {
    return {};
  }

  setConfig(config) {
    if (config?.entity && !String(config.entity).includes(".")) {
      throw new Error("Set 'entity' to a Birdfy camera, or leave it out for all cameras");
    }
    this._config = { ...GALLERY_DEFAULTS, ...config };
    this._rows = Math.max(1, Math.min(8, Math.round(Number(this._config.rows)) || GALLERY_DEFAULTS.rows));
    this._mode = this._config.media_type === "video" ? "video" : "photo";
    this._serial = undefined; // undefined: follow the configured camera
    this._filters = { month: "", date: "", species: "" };
    this._collection = this._config.collection_only === true;
    this._columns = this._columns || 3;
    this._page = 0;
    this._items = [];
    this._total = 0;
    this._result = undefined;
    this._closeViewer();
    if (this._root) this._layout();
    else if (this._hass) this._build(); // given its settings after Home Assistant (the editor's preview)
    if (this._hass) this._refresh();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (!this._config) return;
    if (!this._root) this._build();
    const language = galleryLanguage(hass);
    const visits = this._visitKey(hass);
    if (first || visits !== this._visits || language !== this._language) {
      const relabel = language !== this._language;
      this._visits = visits;
      this._language = language;
      if (relabel) this._labels();
      this._tick();
    }
  }

  getCardSize() {
    return 7;
  }

  getGridOptions() {
    return { columns: "full", rows: "auto", min_columns: 6 };
  }

  connectedCallback() {
    this._timer = setInterval(() => this._tick(), GALLERY_REFRESH_MS);
    this._onVisible = () => {
      if (!document.hidden && this._stale) this._tick();
    };
    document.addEventListener("visibilitychange", this._onVisible);
    if (this._grid) this._observe();
    if (this._detached) {
      this._detached = false;
      this._tick();
    }
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    this._observer?.disconnect();
    this._closeViewer();
    this._detached = true;
  }

  _t(key, vars) {
    return galleryLabel(this._hass, key, vars);
  }

  // Refresh now; or once the page is visible, or the viewer closed, again.
  _tick() {
    if (document.hidden || this._dialog?.open) this._stale = true;
    else this._refresh();
  }

  // Last update of every visit-total sensor: a new visit may have brought new files.
  _visitKey(hass) {
    if (hass.entities !== this._registry) {
      this._registry = hass.entities;
      this._sensors = Object.values(hass.entities || {})
        .filter((entity) => entity.platform === "birdfy_connect" && entity.entity_id.startsWith("sensor."))
        .map((entity) => entity.entity_id);
    }
    return (this._sensors || [])
      .filter((id) => hass.states[id]?.attributes?.visits_by_month !== undefined)
      .map((id) => `${id}=${hass.states[id].last_updated}`)
      .join(",");
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${GALLERY_STYLE}</style>
      <ha-card>
        <div class="header">
          <div><h2></h2><div class="muted totals"></div></div>
          <div class="tabs" role="tablist">
            <button class="tab-photo" role="tab"></button><button class="tab-video" role="tab"></button>
          </div>
        </div>
        <div class="toolbar">
          <select class="camera"></select><select class="month"></select><select class="date"></select>
          <select class="species"></select>
          <button class="collection" aria-pressed="false"></button>
          <button class="refresh"></button>
        </div>
        <div class="muted status" role="status"></div>
        <div class="grid"></div>
        <div class="pager">
          <button class="prev"></button><span class="page"></span><button class="next"></button>
        </div>
        <dialog>
          <button class="close"></button>
          <div class="media"></div>
          <div class="viewer">
            <button class="older"></button><span class="detail"></span><button class="newer"></button>
          </div>
          <div class="actions">
            <button class="collect"></button>
            <div class="confirm" hidden>
              <span class="confirm-text"></span>
              <div><button class="yes"></button><button class="no"></button></div>
            </div>
            <span class="muted collect-status" role="status"></span>
          </div>
        </dialog>
      </ha-card>`;
    this._root = root;
    const q = (selector) => root.querySelector(selector);
    this._grid = q(".grid");
    this._dialog = q("dialog");
    q(".tab-photo").addEventListener("click", () => this._switch("photo"));
    q(".tab-video").addEventListener("click", () => this._switch("video"));
    q(".camera").addEventListener("change", (ev) => {
      this._serial = ev.target.value;
      this._page = 0;
      this._refresh();
    });
    for (const name of ["month", "date", "species"]) {
      q(`.${name}`).addEventListener("change", (ev) => {
        this._filters[name] = ev.target.value;
        if (name === "month") this._filters.date = "";
        this._page = 0;
        this._refresh();
      });
    }
    q(".collection").addEventListener("click", () => {
      this._collection = !this._collection;
      this._page = 0;
      this._refresh();
    });
    q(".refresh").addEventListener("click", () => this._refresh());
    q(".prev").addEventListener("click", () => this._turn(-1));
    q(".next").addEventListener("click", () => this._turn(1));
    q(".older").addEventListener("click", () => this._open(this._active - 1));
    q(".newer").addEventListener("click", () => this._open(this._active + 1));
    q(".close").addEventListener("click", () => this._closeViewer());
    q(".no").addEventListener("click", () => {
      q(".confirm").hidden = true;
      q(".collect").hidden = false;
      q(".collect").disabled = false;
    });
    this._dialog.addEventListener("click", (ev) => {
      if (ev.target === this._dialog) this._closeViewer();
    });
    this._dialog.addEventListener("cancel", (ev) => {
      ev.preventDefault();
      this._closeViewer();
    });
    this._labels();
    this._layout();
    this._observe();
  }

  _q(selector) {
    return this._root.querySelector(selector);
  }

  _labels() {
    if (!this._root) return;
    const set = (selector, icon, text, before = true) => {
      const button = this._q(selector);
      const parts = [galleryIcon(icon)];
      if (text) parts[before ? "push" : "unshift"](document.createTextNode(text));
      button.replaceChildren(...parts);
    };
    this._q(".tab-photo").textContent = this._t("photos");
    this._q(".tab-video").textContent = this._t("videos");
    set(".refresh", "mdi:refresh", this._t("refresh"));
    set(".prev", "mdi:chevron-left", this._t("previous"));
    set(".next", "mdi:chevron-right", this._t("next"), false);
    set(".close", "mdi:close");
    set(".older", "mdi:chevron-left");
    set(".newer", "mdi:chevron-right");
    this._q(".close").setAttribute("aria-label", this._t("close"));
    this._q(".older").setAttribute("aria-label", this._t("older"));
    this._q(".newer").setAttribute("aria-label", this._t("newer"));
    this._q(".yes").textContent = this._t("confirm_yes");
    this._q(".no").textContent = this._t("confirm_no");
    for (const [name, key] of [["camera", "camera_picker"], ["month", "month_picker"], ["date", "date_picker"], ["species", "species_picker"]]) {
      this._q(`.${name}`).setAttribute("aria-label", this._t(key));
    }
    if (this._result) this._show();
  }

  _layout() {
    this._q("h2").textContent = this._config.title || this._t("title");
    this._q(".tabs").hidden = this._config.media_type !== "both";
    this._q(".collection").hidden = this._config.collection_only === true;
    this._pageSize = this._columns * this._rows;
  }

  // As many columns as thumbnails of the chosen size fit; the page keeps its first item.
  _observe() {
    this._observer?.disconnect();
    this._observer = new ResizeObserver((entries) => {
      const width = entries[0]?.contentRect.width || 0;
      if (!width || !this._config) return;
      const minimum = GALLERY_SIZES[this._config.thumbnail_size] || GALLERY_SIZES.medium;
      const columns = Math.max(1, Math.min(20, Math.floor((width + 10) / (minimum + 10))));
      this._grid.style.setProperty("--columns", columns);
      if (columns === this._columns) return;
      const first = this._page * this._pageSize;
      this._columns = columns;
      this._pageSize = columns * this._rows;
      this._page = Math.floor(first / this._pageSize);
      if (this._hass) this._refresh();
    });
    this._observer.observe(this._grid);
  }

  _switch(mode) {
    if (this._mode === mode) return;
    this._mode = mode;
    this._filters.species = "";
    this._page = 0;
    this._refresh();
  }

  _turn(step) {
    this._page += step;
    this._refresh();
  }

  _request() {
    const request = {
      type: "birdfy_connect/gallery",
      kind: this._mode,
      ...this._filters,
      motion: this._config.show_motion !== false,
      animals: this._config.show_animals !== false,
      collection: this._collection,
      offset: this._page * this._pageSize,
      limit: this._pageSize,
    };
    if (this._serial !== undefined) {
      if (this._serial) request.serial = this._serial;
    } else if (this._config.entity) {
      request.entity_id = this._config.entity;
    }
    return request;
  }

  async _refresh() {
    if (!this._hass || !this._config || !this._root) return false;
    this._stale = false;
    const generation = (this._generation = (this._generation || 0) + 1);
    this._q(".status").textContent = this._t("loading");
    let result;
    try {
      result = await this._hass.callWS(this._request());
    } catch (err) {
      if (generation !== this._generation) return false;
      this._result = undefined;
      this._items = [];
      this._total = 0;
      this._render();
      this._q(".status").textContent = this._t("error", { error: (err && (err.message || err.code)) || String(err) });
      return false;
    }
    if (generation !== this._generation) return false;
    const last = Math.max(0, Math.ceil(result.total / this._pageSize) - 1);
    if (this._page > last) {
      this._page = last;
      return this._refresh();
    }
    this._result = result;
    this._items = result.items;
    this._total = result.total;
    this._show();
    return true;
  }

  _fill(name, values, all, label) {
    const select = this._q(`.${name}`);
    const chosen = name === "camera" ? (this._result.serial || "") : this._filters[name];
    const options = [["", all], ...values.map((value) => [value, label(value)])];
    if (chosen && !values.includes(chosen)) options.splice(1, 0, [chosen, label(chosen)]);
    const key = JSON.stringify(options);
    if (select.dataset.options !== key) {
      select.dataset.options = key;
      select.replaceChildren(...options.map(([value, text]) => {
        const option = galleryNode("option", null, text);
        option.value = value;
        return option;
      }));
    }
    select.value = chosen;
  }

  _show() {
    const result = this._result;
    const language = galleryLanguage(this._hass);
    const cameras = result.cameras || [];
    const names = Object.fromEntries(cameras.map((camera) => [camera.serial, camera.name]));
    this._fill("camera", cameras.map((camera) => camera.serial), this._t("all_cameras"), (serial) => names[serial] || serial);
    this._q(".camera").hidden = cameras.length < 2 && !result.serial;
    this._fill("month", result.months, this._t("all_months"),
      (month) => new Date(`${month}-01T12:00:00`).toLocaleDateString(language, { month: "long", year: "numeric" }));
    this._fill("date", result.dates, this._t("all_dates"), (day) => this._day(day));
    const species = [...result.species];
    if (result.unidentified) species.push(GALLERY_UNIDENTIFIED);
    species.push(...result.animals);
    if (result.motion) species.push(GALLERY_MOTION);
    this._fill("species", species, this._t("all_species"), (value) => this._name(value));
    this._q(".tab-photo").setAttribute("aria-selected", String(this._mode === "photo"));
    this._q(".tab-video").setAttribute("aria-selected", String(this._mode === "video"));
    const toggle = this._q(".collection");
    toggle.setAttribute("aria-pressed", String(this._collection));
    toggle.replaceChildren(galleryIcon(this._collection ? "mdi:star" : "mdi:star-outline"),
      document.createTextNode(this._t("collection")));
    const noun = this._mode === "video" ? "videos" : "photos";
    let status;
    if (this._total) {
      const from = this._page * this._pageSize + 1;
      status = this._t(`showing_${noun}`, {
        from: from.toLocaleString(language),
        to: (from + this._items.length - 1).toLocaleString(language),
        total: this._total.toLocaleString(language),
      });
    } else if (this._filters.month || this._filters.date || this._filters.species || result.serial) {
      status = this._t(`none_${noun}`);
    } else {
      status = this._t(this._collection ? "empty_collection" : `nothing_saved_${noun}`);
    }
    if (result.unavailable) status += ` ${this._t("unavailable")}`;
    this._q(".status").textContent = status;
    this._render();
  }

  _name(value) {
    if (value === GALLERY_MOTION) return this._t("motion");
    if (value === GALLERY_UNIDENTIFIED) return this._t("unidentified");
    return value;
  }

  _title(item) {
    if (item.kind === "motion") return this._t("motion");
    if (item.names.length) return item.names.join(", ");
    return this._t(item.kind === "animal" ? "animal" : "unidentified");
  }

  _day(day) {
    return new Date(`${day}T12:00:00`).toLocaleDateString(galleryLanguage(this._hass),
      { month: "short", day: "numeric", year: "numeric" });
  }

  async _resolve(id) {
    return (await this._hass.callWS({ type: "media_source/resolve_media", media_content_id: id })).url;
  }

  _render() {
    const start = this._page * this._pageSize;
    const several = (this._result?.cameras?.length || 0) > 1 && !this._result?.serial;
    const names = Object.fromEntries((this._result?.cameras || []).map((camera) => [camera.serial, camera.name]));
    this._grid.replaceChildren(...this._items.map((item, index) => {
      const tile = galleryNode("button", "tile");
      const title = this._title(item);
      tile.title = `${title} · ${this._day(item.date)} ${item.time}`;
      const thumb = galleryNode("div", "thumb");
      const image = galleryNode("img");
      image.alt = title;
      image.loading = "lazy";
      const picture = this._mode === "video" ? item.poster_media_content_id : item.media_content_id;
      if (picture) {
        thumb.append(image);
        this._resolve(picture).then((url) => {
          image.src = url;
        }).catch(() => image.remove());
      }
      if (this._mode === "video") {
        const play = galleryNode("span", "play");
        play.append(galleryIcon("mdi:play"));
        thumb.append(play);
      }
      if (item.collected) {
        const star = galleryNode("span", "star");
        star.title = this._t("in_collection");
        star.append(galleryIcon("mdi:star"));
        thumb.append(star);
      }
      const when = [this._filters.date ? "" : this._day(item.date), item.time, several ? names[item.serial] || "" : ""];
      const caption = galleryNode("div", "caption");
      caption.append(galleryNode("strong", null, title), galleryNode("span", null, when.filter(Boolean).join(" · ")));
      tile.append(thumb, caption);
      tile.addEventListener("click", () => this._open(start + index));
      return tile;
    }));
    const pages = Math.max(1, Math.ceil(this._total / this._pageSize));
    this._q(".page").textContent = this._t("page", { page: this._page + 1, pages });
    this._q(".prev").disabled = this._page === 0;
    this._q(".next").disabled = this._page + 1 >= pages;
    this._q(".pager").hidden = pages < 2;
  }

  // Viewer ---------------------------------------------------------------------------

  _stopViewer() {
    const request = this._viewing;
    this._viewing = null;
    const video = this._root?.querySelector(".media video");
    if (video) {
      this._volume = video.volume;
      this._muted = video.muted;
      video.pause();
      video.removeAttribute("src");
      video.load();
    }
    if (request) {
      request.abort.abort();
      if (request.url) URL.revokeObjectURL(request.url);
    }
    this._root?.querySelector(".media")?.replaceChildren();
  }

  _closeViewer() {
    this._stopViewer();
    if (this._dialog?.open) this._dialog.close();
    this._shown = (this._shown || 0) + 1;
    if (this._stale && this.isConnected) this._tick();
  }

  async _load(url, request, progress) {
    const response = await fetch(url, { signal: request.abort.signal });
    if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
    const size = Number(response.headers.get("content-length")) || 0;
    if (size > GALLERY_BUFFER_LIMIT) throw new Error("too_large");
    const reader = response.body.getReader();
    const parts = [];
    let received = 0;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        received += value.length;
        if (received > GALLERY_BUFFER_LIMIT) throw new Error("too_large");
        parts.push(value);
        progress(size ? `${Math.min(99, Math.round((received * 100) / size))}%` : `${(received / 1048576).toFixed(1)} MB`);
      }
      request.url = URL.createObjectURL(new Blob(parts, { type: response.headers.get("content-type") || "video/mp4" }));
      return request.url;
    } finally {
      await reader.cancel().catch(() => {});
      reader.releaseLock();
    }
  }

  async _open(index) {
    if (index < 0 || index >= this._total) return;
    this._stopViewer();
    const request = { abort: new AbortController(), url: "" };
    this._viewing = request;
    const current = () => this._viewing === request && !request.abort.signal.aborted;
    const page = Math.floor(index / this._pageSize);
    if (page !== this._page) {
      this._page = page;
      if (!(await this._refresh()) || !current()) return;
    }
    const item = this._items[index - this._page * this._pageSize];
    if (!item) return;
    this._active = index;
    this._shown = (this._shown || 0) + 1;
    const mode = this._mode;
    const media = galleryNode(mode === "video" ? "video" : "img");
    const holder = this._q(".media");
    const waiting = mode === "video" ? galleryNode("p", "muted", this._t("loading_video", { progress: "" })) : null;
    holder.replaceChildren(waiting || media);
    if (mode === "video") {
      media.controls = true;
      media.playsInline = true;
      media.muted = this._muted === true;
      media.volume = this._volume ?? 1;
    } else {
      media.alt = this._title(item);
    }
    this._q(".detail").textContent =
      `${this._title(item)} · ${this._day(item.date)} · ${item.time} · ${index + 1} / ${this._total}`;
    this._q(".older").disabled = index === 0;
    this._q(".newer").disabled = index === this._total - 1;
    this._collectButton(item);
    if (!this._dialog.open) this._dialog.showModal();
    try {
      const url = await this._resolve(item.media_content_id);
      if (!current()) return;
      if (mode !== "video") {
        media.src = url;
        return;
      }
      const source = this._config.video_playback === "streaming" ? url
        : await this._load(url, request, (progress) => {
          if (current()) waiting.textContent = this._t("loading_video", { progress });
        });
      if (!current()) return;
      media.src = source;
      holder.replaceChildren(media);
      try {
        await media.play();
      } catch (err) {
        // Autoplay with sound can be refused: play muted instead.
        if (current() && err.name === "NotAllowedError" && !media.muted) {
          media.muted = true;
          await media.play().catch(() => {});
        }
      }
    } catch (err) {
      if (!current()) return;
      this._stopViewer();
      holder.replaceChildren(galleryNode("p", "muted", this._t(err?.message === "too_large" ? "video_too_large" : "open_failed")));
    }
  }

  _collectButton(item, status = "") {
    const button = this._q(".collect");
    button.hidden = false;
    button.disabled = false;
    this._q(".confirm").hidden = true;
    button.replaceChildren(galleryIcon(item.collected ? "mdi:star-off-outline" : "mdi:star-outline"),
      document.createTextNode(this._t(item.collected ? "remove" : "save")));
    button.onclick = () => this._collect(item, false);
    this._q(".yes").onclick = null;
    this._q(".collect-status").textContent = status;
  }

  async _collect(item, confirm) {
    const mode = this._mode;
    const save = !item.collected;
    const shown = this._shown;
    // Only change the viewer if it still shows this same file.
    const still = () => this._shown === shown && this._dialog.open && this._items.includes(item);
    const button = this._q(".collect");
    const status = this._q(".collect-status");
    button.disabled = true;
    this._q(".confirm").hidden = true;
    status.textContent = this._t(save ? "saving" : "removing");
    let result;
    try {
      result = await this._hass.callWS({ type: "birdfy_connect/collection", kind: mode, file: item.file, save, confirm });
    } catch (err) {
      if (!still()) return;
      button.hidden = false;
      button.disabled = false;
      const key = `error_${err?.code}`;
      status.textContent = this._t(key in GALLERY_LABELS.en ? key : "error_other");
      return;
    }
    if (result.confirm && still()) {
      this._q(".confirm-text").textContent = this._t(`confirm_${result.confirm}_${mode}`,
        { days: result.days, limit: Number(result.limit_gb).toLocaleString(galleryLanguage(this._hass)) });
      this._q(".yes").onclick = () => {
        if (still()) this._collect(item, true);
      };
      button.hidden = true;
      this._q(".confirm").hidden = false;
      status.textContent = "";
      return;
    }
    if (result.confirm) return;
    const gone = result.deleted || (this._collection && !result.collected);
    if (!gone) {
      item.collected = result.collected;
      if (result.media_content_id) item.media_content_id = result.media_content_id;
    }
    if (!still()) {
      // The viewer moved on meanwhile: list again once it closes, and if it's back on
      // this file, show its new state.
      this._stale = true;
      const back = this._dialog.open && this._items[this._active - this._page * this._pageSize] === item;
      if (gone && back) this._closeViewer(); // it's no longer there, or no longer in this view
      else if (!gone) {
        this._render();
        if (back) this._collectButton(item);
      }
      if (!this._dialog.open) this._tick();
      return;
    }
    if (gone) {
      this._stale = true;
      this._closeViewer();
      return;
    }
    const message = result.collected ? "saved" : result.delete_failed ? "removed_not_deleted"
      : result.waiting_for_clock ? "removed_waiting" : "removed";
    this._collectButton(item, this._t(message));
    this._render();
  }
}

class BirdfyGalleryCardEditor extends HTMLElement {
  setConfig(config) {
    // Empty YAML values show as the default.
    this._config = Object.fromEntries(
      Object.entries(config || {}).filter(([, value]) => value !== "" && value !== null && value !== undefined)
    );
    this._dataChanged = true;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _render() {
    if (!this._hass || !this._config) return;
    const t = (key) => galleryLabel(this._hass, key);
    if (!this._form) {
      const labels = {
        title: "editor_title",
        entity: "editor_entity",
        media_type: "editor_media",
        rows: "editor_rows",
        thumbnail_size: "editor_size",
        show_motion: "editor_motion",
        show_animals: "editor_animals",
        collection_only: "editor_collection",
        video_playback: "editor_playback",
      };
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => galleryLabel(this._hass, labels[schema.name] || schema.name);
      this._form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const value = { ...ev.detail.value };
        // Keep the YAML short: drop empty and default values.
        for (const key of Object.keys(value)) {
          if (value[key] === "" || value[key] === undefined || value[key] === null) delete value[key];
          else if (key in GALLERY_DEFAULTS && value[key] === GALLERY_DEFAULTS[key]) delete value[key];
        }
        this._config = value;
        this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: value }, bubbles: true, composed: true }));
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    const language = galleryLanguage(this._hass);
    if (language !== this._language) {
      this._language = language;
      const select = (values, prefix) => ({
        select: { mode: "dropdown", options: values.map((value) => ({ value, label: t(`${prefix}_${value}`) })) },
      });
      this._form.schema = [
        { name: "title", selector: { text: {} } },
        { name: "entity", selector: { entity: { domain: "camera", integration: "birdfy_connect" } } },
        { name: "media_type", required: true, selector: select(["both", "photo", "video"], "media") },
        { name: "rows", required: true, selector: { number: { min: 1, max: 8, mode: "box" } } },
        { name: "thumbnail_size", required: true, selector: select(["small", "medium", "large"], "size") },
        { name: "show_motion", selector: { boolean: {} } },
        { name: "show_animals", selector: { boolean: {} } },
        { name: "collection_only", selector: { boolean: {} } },
        { name: "video_playback", required: true, selector: select(["buffered", "streaming"], "playback") },
      ];
    }
    if (this._dataChanged) {
      this._dataChanged = false;
      this._form.data = { ...GALLERY_DEFAULTS, ...this._config };
    }
  }
}

// Register a custom element, and once more when Home Assistant has started (as the
// history cards do: before 2026.11 it can load this file before its app).
function galleryDefine(tag, elementClass) {
  const define = () => customElements.get(tag) || customElements.define(tag, elementClass);
  define();
  customElements.whenDefined("home-assistant").then(define);
}

galleryDefine("birdfy-gallery-card-editor", BirdfyGalleryCardEditor);
if (!customElements.get("birdfy-gallery-card")) {
  galleryDefine("birdfy-gallery-card", BirdfyGalleryCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-gallery-card",
    name: "Birdfy gallery",
    description: "The saved photos and videos, by month, day and species, with your Collection.",
    preview: true,
  });
}
