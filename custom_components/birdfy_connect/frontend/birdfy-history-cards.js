/*
 * Birdfy visit history cards for Home Assistant. They read the integration's
 * visit history, so they include imported earlier visits, for one camera or
 * all cameras together. Labels follow the user's language.
 *
 * Recap card (custom:birdfy-recap-card): visits, species and active days of
 * a period, with new species, visits by time of day and a species breakdown
 * (birdfy_connect/recap).
 *
 *   type: custom:birdfy-recap-card
 *   entity: camera.feeder_live_view   # optional: one camera (default: all)
 *   period: this_month                # today, yesterday, this_week, last_7_days,
 *                                     # this_month, last_30_days, last_month,
 *                                     # this_year, all, a month
 *                                     # ("2026-11") or a year ("2026")
 *   stats_layout: row                 # row or column
 *   show_today: true
 *   show_species: true
 *   show_new_species: true
 *   show_hours: true
 *
 * Life list card (custom:birdfy-life-list-card): every species seen, with
 * its visits and first and last sighting (birdfy_connect/life_list).
 *
 *   type: custom:birdfy-life-list-card
 *   entity: camera.feeder_live_view   # optional: one camera (default: all)
 *   sort: newest                      # newest, first, recent, count or name
 *   show_dates: true
 *
 * Collage card (custom:birdfy-collage-card): an illustration of every species
 * of a period, larger the more often it came (birdfy_connect/collage). Tap a
 * bird for its latest photo and clip.
 *
 *   type: custom:birdfy-collage-card
 *   entity: camera.feeder_live_view   # optional: one camera (default: all)
 *   period: last_7_days               # as in the recap card
 *   show_names: true
 */

const RECAP_REFRESH_MS = 10 * 60 * 1000;
const RECAP_PERIODS = [
  "today", "yesterday", "this_week", "last_7_days", "this_month", "last_30_days", "last_month", "this_year", "all",
];
const RECAP_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

const RECAP_LABELS = {
  en: {
    last_7_days: "Last 7 days",
    last_30_days: "Last 30 days",
    collage_title: "Bird collage",
    collage_error: "Couldn't load the collage: {error}",
    close: "Close",
    play_video: "Play the clip",
    photo_gone: "Birdfy no longer has a photo of this visit.",
    video_gone: "The clip can't be played.",
    editor_names: "Show the names",
    title: "Bird visits",
    today: "Today",
    yesterday: "Yesterday",
    this_week: "This week",
    this_month: "This month",
    last_month: "Last month",
    this_year: "This year",
    all: "All history",
    all_cameras: "All cameras",
    period_picker: "Period",
    camera_picker: "Camera",
    visits: "Visits",
    species: "Species",
    active_days: "Active days",
    new_one: "New species",
    new_many: "{n} new species",
    new_chip: "New",
    today_new: "{n} new",
    breakdown: "Species breakdown",
    unidentified: "Not identified",
    no_species: "No identified species in this period.",
    since: "History since {date}",
    importing: "Importing earlier visits…",
    empty: "No visits recorded yet.",
    loading: "Loading…",
    error: "Couldn't load the recap: {error}",
    life_error: "Couldn't load the life list: {error}",
    editor_title: "Title (optional)",
    editor_entity: "Camera (leave empty for all cameras)",
    editor_period: "Default period",
    editor_layout: "Statistics layout",
    layout_row: "In a row",
    layout_column: "In a column",
    editor_today: "Show today's visits",
    editor_species: "Show the species breakdown",
    editor_new: "Highlight new species",
    hours: "Time of day",
    busiest: "Busiest around {hour}",
    life_title: "Species life list",
    life_count_one: "1 species",
    life_count: "{n} species",
    sort_picker: "Sort",
    sort_newest: "Newest species",
    sort_first: "In order seen",
    sort_recent: "Recently seen",
    sort_count: "Most visits",
    sort_name: "Name",
    first_seen: "First seen {date}",
    last_seen: "last seen {date}",
    visit_one: "1 visit",
    visit_many: "{n} visits",
    life_empty: "No species identified yet.",
    editor_hours: "Show visits by time of day",
    editor_sort: "Sort order",
    editor_dates: "Show first and last sightings",
  },
  hu: {
    last_7_days: "Elmúlt 7 nap",
    last_30_days: "Elmúlt 30 nap",
    collage_title: "Madárkollázs",
    collage_error: "A kollázs nem tölthető be: {error}",
    close: "Bezárás",
    play_video: "Felvétel lejátszása",
    photo_gone: "A Birdfynál már nincs meg ennek a látogatásnak a fotója.",
    video_gone: "A felvétel nem játszható le.",
    editor_names: "Nevek mutatása",
    title: "Madárlátogatások",
    today: "Ma",
    yesterday: "Tegnap",
    this_week: "Ez a hét",
    this_month: "Ez a hónap",
    last_month: "Előző hónap",
    this_year: "Ez az év",
    all: "Teljes előzmény",
    all_cameras: "Minden kamera",
    period_picker: "Időszak",
    camera_picker: "Kamera",
    visits: "Látogatás",
    species: "Faj",
    active_days: "Aktív nap",
    new_one: "Új faj",
    new_many: "{n} új faj",
    new_chip: "Új",
    today_new: "{n} új",
    breakdown: "Fajok",
    unidentified: "Nem azonosított",
    no_species: "Ebben az időszakban nincs azonosított faj.",
    since: "Előzmények kezdete: {date}",
    importing: "Korábbi látogatások importálása…",
    empty: "Még nincs rögzített látogatás.",
    loading: "Betöltés…",
    error: "Az összesítő nem tölthető be: {error}",
    life_error: "A fajlista nem tölthető be: {error}",
    editor_title: "Cím (nem kötelező)",
    editor_entity: "Kamera (üresen hagyva minden kamera)",
    editor_period: "Alapértelmezett időszak",
    editor_layout: "Statisztika elrendezése",
    layout_row: "Egy sorban",
    layout_column: "Egy oszlopban",
    editor_today: "A mai látogatások mutatása",
    editor_species: "A fajok listájának mutatása",
    editor_new: "Új fajok kiemelése",
    hours: "Napszakok szerint",
    busiest: "A legtöbb látogatás {hour} óra körül",
    life_title: "Fajlista",
    life_count_one: "1 faj",
    life_count: "{n} faj",
    sort_picker: "Rendezés",
    sort_newest: "Legújabb fajok",
    sort_first: "Észlelés sorrendjében",
    sort_recent: "Legutóbb látott",
    sort_count: "Legtöbb látogatás",
    sort_name: "Név",
    first_seen: "Először: {date}",
    last_seen: "utoljára: {date}",
    visit_one: "1 látogatás",
    visit_many: "{n} látogatás",
    life_empty: "Még nincs azonosított faj.",
    editor_hours: "Látogatások napszakonkénti mutatása",
    editor_sort: "Rendezés",
    editor_dates: "Első és utolsó észlelés mutatása",
  },
  de: {
    last_7_days: "Letzte 7 Tage",
    last_30_days: "Letzte 30 Tage",
    collage_title: "Vogelcollage",
    collage_error: "Die Collage konnte nicht geladen werden: {error}",
    close: "Schließen",
    play_video: "Aufnahme abspielen",
    photo_gone: "Birdfy hat kein Foto dieses Besuchs mehr.",
    video_gone: "Die Aufnahme kann nicht abgespielt werden.",
    editor_names: "Namen anzeigen",
    title: "Vogelbesuche",
    today: "Heute",
    yesterday: "Gestern",
    this_week: "Diese Woche",
    this_month: "Dieser Monat",
    last_month: "Letzter Monat",
    this_year: "Dieses Jahr",
    all: "Gesamter Verlauf",
    all_cameras: "Alle Kameras",
    period_picker: "Zeitraum",
    camera_picker: "Kamera",
    visits: "Besuche",
    species: "Arten",
    active_days: "Aktive Tage",
    new_one: "Neue Art",
    new_many: "{n} neue Arten",
    new_chip: "Neu",
    today_new: "{n} neu",
    breakdown: "Artenübersicht",
    unidentified: "Nicht erkannt",
    no_species: "Keine erkannten Arten in diesem Zeitraum.",
    since: "Verlauf seit {date}",
    importing: "Frühere Besuche werden importiert…",
    empty: "Noch keine Besuche aufgezeichnet.",
    loading: "Wird geladen…",
    error: "Die Übersicht konnte nicht geladen werden: {error}",
    life_error: "Die Artenliste konnte nicht geladen werden: {error}",
    editor_title: "Titel (optional)",
    editor_entity: "Kamera (leer lassen für alle Kameras)",
    editor_period: "Standardzeitraum",
    editor_layout: "Anordnung der Statistik",
    layout_row: "In einer Reihe",
    layout_column: "In einer Spalte",
    editor_today: "Heutige Besuche anzeigen",
    editor_species: "Artenübersicht anzeigen",
    editor_new: "Neue Arten hervorheben",
    hours: "Tageszeit",
    busiest: "Die meisten Besuche gegen {hour}",
    life_title: "Artenliste",
    life_count_one: "1 Art",
    life_count: "{n} Arten",
    sort_picker: "Sortierung",
    sort_newest: "Neueste Arten",
    sort_first: "In Reihenfolge der Sichtung",
    sort_recent: "Zuletzt gesehen",
    sort_count: "Meiste Besuche",
    sort_name: "Name",
    first_seen: "Zuerst gesehen am {date}",
    last_seen: "zuletzt am {date}",
    visit_one: "1 Besuch",
    visit_many: "{n} Besuche",
    life_empty: "Noch keine Arten erkannt.",
    editor_hours: "Besuche nach Tageszeit anzeigen",
    editor_sort: "Sortierung",
    editor_dates: "Erste und letzte Sichtung anzeigen",
  },
};

const RECAP_DEFAULTS = {
  period: "this_month",
  stats_layout: "row",
  show_today: true,
  show_species: true,
  show_new_species: true,
  show_hours: true,
};

const COLLAGE_DEFAULTS = { period: "last_7_days", show_names: true };
const LIFE_LIST_DEFAULTS = { sort: "newest", show_dates: true };
const LIFE_LIST_SORTS = ["newest", "first", "recent", "count", "name"];

function recapLanguage(hass) {
  return String((hass && (hass.locale?.language || hass.language)) || "en");
}

function recapLabel(hass, key, vars = {}) {
  const labels = RECAP_LABELS[recapLanguage(hass).split("-")[0]] || RECAP_LABELS.en;
  const text = labels[key] ?? RECAP_LABELS.en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (_, name) => String(vars[name] ?? ""));
}

// 0 = Monday … 6 = Sunday, from the user's Home Assistant profile.
function recapFirstWeekday(hass) {
  const setting = hass?.locale?.first_weekday;
  if (RECAP_WEEKDAYS.includes(setting)) return RECAP_WEEKDAYS.indexOf(setting);
  try {
    const locale = new Intl.Locale(recapLanguage(hass));
    const info = locale.getWeekInfo ? locale.getWeekInfo() : locale.weekInfo;
    if (info && info.firstDay) return (info.firstDay + 6) % 7;
  } catch (e) {
    // Older browsers: Monday.
  }
  return 0;
}

const recapEscape = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const recapError = (err) => (err && (err.message || err.code)) || String(err);

const HISTORY_CARD_STYLE = `
  :host { display: block; }
  ha-card { padding: 16px; box-sizing: border-box; overflow: hidden; }
  .header { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px;
    flex-wrap: wrap; margin-bottom: 14px; }
  h2 { font-size: 20px; font-weight: 600; margin: 0; line-height: 1.25; color: var(--primary-text-color); }
  h3 { font-size: 14px; font-weight: 600; margin: 0 0 4px; color: var(--primary-text-color); }
  .muted { color: var(--secondary-text-color); font-size: 13px; line-height: 1.45; }
  .pickers { display: flex; gap: 8px; flex-wrap: wrap; }
  .pickers:empty { display: none; }
  select { font: inherit; font-size: 14px; color: var(--primary-text-color); cursor: pointer;
    background: var(--secondary-background-color, var(--card-background-color));
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 10px; }
  select:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .footer { margin-top: 14px; }
  .empty { padding: 24px 8px; text-align: center; color: var(--secondary-text-color); }
`;

/*
 * What both history cards share: the card is built once and then updated in
 * place, so an open picker stays open and keeps the keyboard focus. The
 * history is fetched again when a visit-total sensor of the integration
 * changes (including its attributes, e.g. a species identified later), every
 * ten minutes while the page is visible, and when the language changes.
 */
class BirdfyHistoryCard extends HTMLElement {
  setConfig(config) {
    if (config?.entity && !String(config.entity).includes(".")) {
      throw new Error("Set 'entity' to a Birdfy camera, or leave it out for all cameras");
    }
    const previous = this._config;
    this._config = this._normalize({ ...this._defaults(), ...config });
    // Editing the title or a display option must not fetch again.
    if (previous && this._fetchKey(previous) === this._fetchKey(this._config)) {
      this._reconfigure(previous);
      this._render();
      return;
    }
    this._serial = undefined; // undefined: follow the configured camera
    this._result = undefined;
    this._error = undefined;
    this._reset();
    if (this._hass) this._refresh();
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    const locale = `${recapLanguage(hass)}|${recapFirstWeekday(hass)}`;
    const visits = this._visitKey(hass);
    if (first || visits !== this._visits || locale !== this._locale) {
      this._visits = visits;
      this._locale = locale;
      this._tick();
    }
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 12, rows: "auto", min_columns: 6 };
  }

  connectedCallback() {
    // Also moves "today" and "this week" on after midnight.
    this._timer = setInterval(() => this._tick(), RECAP_REFRESH_MS);
    this._onVisible = () => {
      if (!document.hidden && this._stale) this._refresh();
    };
    document.addEventListener("visibilitychange", this._onVisible);
    // Put back on a dashboard: catch up with what changed meanwhile.
    if (this._detached || this._stale) {
      this._detached = false;
      this._tick();
    }
  }

  disconnectedCallback() {
    clearInterval(this._timer);
    document.removeEventListener("visibilitychange", this._onVisible);
    this._detached = true;
  }

  _reconfigure() {}

  // Refresh now, or once the page is visible again.
  _tick() {
    if (document.hidden) this._stale = true;
    else this._refresh();
  }

  // Last update of every visit-total sensor of the integration.
  _visitKey(hass) {
    let ids;
    if (hass.entities) {
      // The entity registry only changes when entities are added or removed.
      if (hass.entities !== this._registry) {
        this._registry = hass.entities;
        this._sensors = Object.values(hass.entities)
          .filter((entity) => entity.platform === "birdfy_connect" && entity.entity_id.startsWith("sensor."))
          .map((entity) => entity.entity_id);
      }
      ids = this._sensors;
    } else {
      ids = Object.keys(hass.states).filter((id) => id.startsWith("sensor."));
    }
    return ids
      .filter((id) => hass.states[id]?.attributes?.visits_by_month !== undefined)
      .map((id) => `${id}=${hass.states[id].last_updated}`)
      .join(",");
  }

  _cameraRequest(request) {
    if (this._serial !== undefined) {
      if (this._serial) request.serial = this._serial;
    } else if (this._config.entity) {
      request.entity_id = this._config.entity;
    }
    return request;
  }

  _build() {
    const root = this.attachShadow({ mode: "open" });
    root.innerHTML = `
      <style>${HISTORY_CARD_STYLE}${this._style()}</style>
      <ha-card>
        <div class="header">
          <div>
            <h2></h2>
            <div class="muted subtitle"></div>
          </div>
          <div class="pickers"></div>
        </div>
        <div class="body"></div>
      </ha-card>`;
    this._root = root;
  }

  async _refresh() {
    if (!this._hass || !this._config) return;
    if (this._loading) {
      this._again = true;
      return;
    }
    this._loading = true;
    this._stale = false;
    if (!this._result) this._render();
    const request = this._request();
    const asked = JSON.stringify(request);
    let result;
    let error;
    try {
      result = await this._hass.callWS(request);
    } catch (err) {
      error = recapError(err);
    }
    this._loading = false;
    // The camera or period changed while this was loading: ask again instead.
    if (asked !== JSON.stringify(this._request())) {
      this._again = true;
    } else {
      if (error === undefined) this._result = result;
      this._error = error;
      this._render();
    }
    if (this._again) {
      this._again = false;
      this._refresh();
    }
  }

  _cameraPicker(result, t) {
    if (result.cameras.length <= 1) return [];
    return [
      {
        name: "camera",
        label: t("camera_picker"),
        options: recapOption("", t("all_cameras")) + result.cameras.map((c) => recapOption(c.serial, c.name)).join(""),
      },
    ];
  }

  _cameraName(result) {
    const camera = result.serial && result.cameras.find((c) => c.serial === result.serial);
    return camera ? camera.name : "";
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this._root) this._build();
    const t = (key, vars) => recapLabel(this._hass, key, vars);
    const result = this._result;
    this._root.querySelector("h2").textContent = this._config.title || t(this._titleKey());
    this._root.querySelector(".subtitle").textContent = result ? this._subtitle(result) : "";
    // Each picker stays in place (keeping an open list and the focus); only
    // its options are replaced, and only when they change.
    const holder = this._root.querySelector(".pickers");
    const pickers = result ? this._pickers(result) : [];
    const wanted = new Set(pickers.map((picker) => picker.name));
    for (const select of [...holder.querySelectorAll("select")]) {
      if (!wanted.has(select.className)) select.remove();
    }
    pickers.forEach((picker, index) => {
      let select = holder.querySelector(`select.${picker.name}`);
      if (!select) {
        select = document.createElement("select");
        select.className = picker.name;
        select.addEventListener("change", () => this._picked(select));
      }
      if (holder.children[index] !== select) holder.insertBefore(select, holder.children[index] || null);
      select.setAttribute("aria-label", picker.label);
      if (select.dataset.options !== picker.options) {
        select.dataset.options = picker.options;
        select.innerHTML = picker.options;
      }
      const value = this._pickerValue(select, result);
      if (select.value !== value) select.value = value;
    });
    this._root.querySelector(".body").innerHTML = result
      ? this._body(result)
      : `<div class="empty">${recapEscape(this._error ? t(this._errorKey(), { error: this._error }) : t("loading"))}</div>`;
  }

  _footer(text) {
    const parts = [text];
    if (this._error) parts.push(recapLabel(this._hass, this._errorKey(), { error: this._error }));
    const shown = parts.filter(Boolean);
    return shown.length ? `<div class="footer muted">${recapEscape(shown.join(" · "))}</div>` : "";
  }
}

// A period from YAML: "period: 2026" arrives as a number, an empty one as null.
const recapPeriod = (value) => String(value ?? "").trim() || RECAP_DEFAULTS.period;

const recapOption = (value, text) => `<option value="${recapEscape(value)}">${recapEscape(text)}</option>`;

class BirdfyRecapCard extends BirdfyHistoryCard {
  static getStubConfig() {
    return {};
  }

  static getConfigElement() {
    return document.createElement("birdfy-recap-card-editor");
  }

  _defaults() {
    return RECAP_DEFAULTS;
  }

  _normalize(config) {
    config.period = recapPeriod(config.period);
    return config;
  }

  _fetchKey(config) {
    return `${config.entity || ""}|${config.period}`;
  }

  _reset() {
    this._period = this._config.period;
  }

  _titleKey() {
    return "title";
  }

  _errorKey() {
    return "error";
  }

  _request() {
    return this._cameraRequest({
      type: "birdfy_connect/recap",
      period: this._period,
      first_weekday: recapFirstWeekday(this._hass),
    });
  }

  _picked(select) {
    if (select.classList.contains("period")) this._period = select.value;
    else this._serial = select.value;
    this._refresh();
  }

  _pickerValue(select, result) {
    if (select.classList.contains("period")) return this._period;
    return this._serial !== undefined ? this._serial : result.serial || "";
  }

  _date(day, options) {
    return new Date(`${day}T12:00:00`).toLocaleDateString(recapLanguage(this._hass), options);
  }

  _subtitle(result) {
    const t = (key) => recapLabel(this._hass, key);
    const period = result.period;
    let text;
    if (period === "today" || period === "yesterday") {
      text = `${t(period)} · ${this._date(result.start, { weekday: "long", month: "long", day: "numeric" })}`;
    } else if (["this_week", "last_7_days", "last_30_days"].includes(period)) {
      const short = { month: "short", day: "numeric" };
      text = `${t(period)} · ${this._date(result.start, short)} – ${this._date(result.end, short)}`;
    } else if (period === "all") {
      text = t("all");
    } else if (period === "this_year" || /^[0-9]{4}$/.test(period)) {
      text = result.start.slice(0, 4);
    } else {
      text = this._date(result.start, { month: "long", year: "numeric" });
    }
    const camera = this._cameraName(result);
    return camera ? `${text} · ${camera}` : text;
  }

  _body(result) {
    const hass = this._hass;
    const t = (key, vars) => recapLabel(hass, key, vars);
    const num = (value) => Number(value || 0).toLocaleString(recapLanguage(hass));
    const config = this._config;
    const metric = (icon, value, label) =>
      `<div class="metric"><ha-icon icon="${icon}"></ha-icon><strong>${num(value)}</strong><span>${recapEscape(label)}</span></div>`;
    const showNew = config.show_new_species !== false;
    const fresh = showNew ? result.new_species : [];
    const freshSet = new Set(fresh);
    const species = Object.entries(result.species);
    const unidentified = result.unidentified_visits || 0;
    const max = Math.max(species.length ? species[0][1] : 1, unidentified);
    const bars = species
      .map(
        ([name, count]) =>
          `<div class="row"><div class="label"><span>${recapEscape(name)}${
            freshSet.has(name) ? `<span class="chip">${recapEscape(t("new_chip"))}</span>` : ""
          }</span><strong>${num(count)}</strong></div><div class="track"><div class="fill" style="width:${Math.max(
            2,
            (count / max) * 100
          )}%"></div></div></div>`
      )
      .join("");
    const other = unidentified
      ? `<div class="row other"><div class="label"><span>${recapEscape(t("unidentified"))}</span><strong>${num(
          unidentified
        )}</strong></div><div class="track"><div class="fill" style="width:${Math.max(
          2,
          (unidentified / max) * 100
        )}%"></div></div></div>`
      : "";
    const today = result.today;
    const todayNew = showNew ? today.new_species.length : 0;
    const todayLine = [
      today.visits === 1 ? t("visit_one") : t("visit_many", { n: num(today.visits) }),
      today.species_count === 1 ? t("life_count_one") : t("life_count", { n: num(today.species_count) }),
    ].join(" · ");
    return (
      `<div class="metrics ${config.stats_layout === "column" ? "column" : ""}">` +
      metric("mdi:bird", result.visits, t("visits")) +
      metric("mdi:feather", result.species_count, t("species")) +
      metric("mdi:calendar-check", result.active_days, t("active_days")) +
      `</div>` +
      (fresh.length
        ? `<div class="new"><ha-icon icon="mdi:star-shooting"></ha-icon><div><strong>${recapEscape(
            fresh.length === 1 ? t("new_one") : t("new_many", { n: num(fresh.length) })
          )}</strong><span>${recapEscape(fresh.join(", "))}</span></div></div>`
        : "") +
      (config.show_today !== false && result.period !== "today"
        ? `<div class="today"><ha-icon icon="mdi:calendar-today"></ha-icon><strong>${recapEscape(
            t("today")
          )}</strong><span>${recapEscape(todayLine)}</span>${
            todayNew ? `<strong class="today-new">${recapEscape(t("today_new", { n: num(todayNew) }))}</strong>` : ""
          }</div>`
        : "") +
      (config.show_hours !== false && result.visits ? this._hours(result.hours) : "") +
      (config.show_species !== false
        ? `<div class="species"><h3>${recapEscape(t("breakdown"))}</h3>${
            (bars || `<div class="muted">${recapEscape(t("no_species"))}</div>`) + other
          }</div>`
        : "") +
      this._footer(
        result.importing
          ? t("importing")
          : result.earliest_visit
            ? t("since", { date: this._date(result.earliest_visit, { year: "numeric", month: "short", day: "numeric" }) })
            : t("empty")
      )
    );
  }

  _hours(hours) {
    const lang = recapLanguage(this._hass);
    const hourLabel = (hour) => new Date(2000, 0, 1, hour).toLocaleTimeString(lang, { hour: "numeric" });
    const max = Math.max(...hours, 1);
    const peak = hours.indexOf(Math.max(...hours));
    const bars = hours
      .map(
        (count, hour) =>
          `<div class="${count ? "" : "zero"}" style="height:${count ? Math.max(4, (count / max) * 100) : 2}%" title="${recapEscape(
            `${hourLabel(hour)}: ${count}`
          )}"></div>`
      )
      .join("");
    return (
      `<div class="hours"><div class="hours-head"><h3>${recapEscape(recapLabel(this._hass, "hours"))}</h3>` +
      `<span class="muted">${recapEscape(recapLabel(this._hass, "busiest", { hour: hourLabel(peak) }))}</span></div>` +
      `<div class="hour-bars">${bars}</div>` +
      `<div class="hour-labels">${[0, 6, 12, 18].map((hour) => `<span>${recapEscape(hourLabel(hour))}</span>`).join("")}</div></div>`
    );
  }

  _pickers(result) {
    const t = (key) => recapLabel(this._hass, key);
    const months = result.months.map((month) => recapOption(month, this._date(`${month}-01`, { month: "long", year: "numeric" })));
    const years = result.years.map((year) => recapOption(year, year));
    // A month or year chosen earlier stays selectable even with no visits in it.
    const extra =
      RECAP_PERIODS.includes(this._period) || result.months.includes(this._period) || result.years.includes(this._period)
        ? ""
        : recapOption(this._period, this._period);
    return [
      ...this._cameraPicker(result, t),
      {
        name: "period",
        label: t("period_picker"),
        options:
          RECAP_PERIODS.map((p) => recapOption(p, t(p))).join("") +
          extra +
          (months.length ? `<optgroup label="—">${months.join("")}</optgroup>` : "") +
          (years.length ? `<optgroup label="—">${years.join("")}</optgroup>` : ""),
      },
    ];
  }

  _style() {
    return `
      .metrics { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
      .metrics.column { grid-template-columns: 1fr; }
      .metric { display: grid; gap: 4px; min-width: 0; overflow-wrap: anywhere; padding: 10px;
        border: 1px solid var(--divider-color); border-radius: 12px;
        background: color-mix(in srgb, var(--primary-color) 7%, transparent); }
      .metric ha-icon { color: var(--primary-color); --mdc-icon-size: 20px; }
      .metric strong { font-size: 28px; font-weight: 650; line-height: 1.1; color: var(--primary-text-color); }
      .metric span { font-size: 12px; color: var(--secondary-text-color); }
      .new, .today { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 12px;
        padding: 10px 12px; border-radius: 10px; font-size: 13px; color: var(--primary-text-color); }
      .new { background: color-mix(in srgb, var(--warning-color, #f4b740) 14%, transparent);
        border: 1px solid color-mix(in srgb, var(--warning-color, #f4b740) 45%, transparent); flex-wrap: nowrap; }
      .new ha-icon { color: var(--warning-color, #f4b740); flex: none; }
      .new div { display: grid; gap: 2px; }
      .today { background: var(--secondary-background-color); }
      .today ha-icon { --mdc-icon-size: 18px; color: var(--secondary-text-color); }
      .today-new { color: var(--warning-color, #f4b740); }
      .species { display: grid; gap: 8px; margin-top: 16px; }
      .label { display: flex; justify-content: space-between; gap: 12px; font-size: 13px;
        color: var(--primary-text-color); }
      .track { height: 6px; margin-top: 3px; background: var(--divider-color); border-radius: 6px; overflow: hidden; }
      .fill { height: 100%; background: var(--primary-color); border-radius: 6px; }
      .other .label { color: var(--secondary-text-color); }
      .other .fill { background: var(--secondary-text-color); }
      .chip { display: inline-block; margin-left: 6px; padding: 0 7px; border-radius: 999px; font-size: 11px;
        font-weight: 600; line-height: 1.6; background: var(--warning-color, #f4b740); color: #1b1b1b; }
      .hours { margin-top: 16px; }
      .hours-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; }
      .hour-bars { display: grid; grid-template-columns: repeat(24, minmax(0, 1fr)); gap: 2px; align-items: end;
        height: 56px; margin-top: 6px; }
      .hour-bars div { background: var(--primary-color); border-radius: 2px 2px 0 0; min-height: 1px; }
      .hour-bars div.zero { background: var(--divider-color); }
      .hour-labels { display: grid; grid-template-columns: repeat(4, 1fr); margin-top: 4px; font-size: 11px;
        color: var(--secondary-text-color); }
    `;
  }
}

// Illustrations by AvianVisitors and HABirdDashboard (MIT licence), loaded one
// per species seen from this repository's "species-art" branch, which holds
// small versions of them (scripts/build_art_images.py). The commit is fixed, so an
// illustration never changes under a released card.
const ART_URL = "https://cdn.jsdelivr.net/gh/adkulik/ha-birdfy@b89d858f05ac299cb865a98cd375f2cbd823430b/illustrations/";
const ART_RETRY_MS = 10 * 60 * 1000;
const COLLAGE_CELL = 4; // px per cell of the layout grid
const COLLAGE_MASK = 64; // longest side of an outline, in points

const collageArt = new Map(); // name -> { image, outline } (undefined outline: loading, null: failed)

// The outline of an illustration, read from its transparency.
function collageOutline(image) {
  const scale = COLLAGE_MASK / Math.max(image.naturalWidth, image.naturalHeight);
  const w = Math.max(1, Math.round(image.naturalWidth * scale));
  const h = Math.max(1, Math.round(image.naturalHeight * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.drawImage(image, 0, 0, w, h);
  const pixels = context.getImageData(0, 0, w, h).data;
  const solid = new Uint8Array(w * h);
  for (let i = 0; i < solid.length; i++) solid[i] = pixels[i * 4 + 3] > 40 ? 1 : 0;
  return { w, h, solid, aspect: image.naturalWidth / image.naturalHeight };
}

function collageLoad(name) {
  let art = collageArt.get(name);
  // After a failure (offline, for example) the name is shown instead for a while.
  if (!art || (art.failed && Date.now() - art.failed > ART_RETRY_MS)) {
    art = { outline: undefined };
    collageArt.set(name, art);
    art.ready = new Promise((resolve) => {
      const image = new Image();
      image.crossOrigin = "anonymous";
      image.onload = () => {
        try {
          art.outline = collageOutline(image);
        } catch (e) {
          art.outline = null;
        }
        resolve();
      };
      image.onerror = () => {
        art.outline = null;
        art.failed = Date.now();
        resolve();
      };
      image.src = `${ART_URL}${encodeURIComponent(name)}.webp`;
    });
  }
  return art;
}

/*
 * Place the birds around the middle without overlaps, following their outlines:
 * the largest first, each in the free spot nearest the centre. Every bird gets
 * { x, y, w, h } in px. The size is the largest at which the whole flock fits.
 */
function collageLayout(birds, width, height) {
  const cols = Math.floor(width / COLLAGE_CELL);
  const rows = Math.floor(height / COLLAGE_CELL);
  if (!birds.length || cols < 10 || rows < 10) return false;
  const spots = [];
  for (let y = 0; y < rows; y += 2) {
    for (let x = 0; x < cols; x += 2) {
      spots.push([x, y, Math.hypot((x - cols / 2) / cols, (y - rows / 2) / rows)]);
    }
  }
  spots.sort((a, b) => a[2] - b[2]);
  const order = [...birds].sort((a, b) => b.weight - a.weight);

  const place = (size) => {
    const taken = new Uint8Array(cols * rows);
    const placed = [];
    for (const bird of order) {
      const { outline } = bird;
      const side = Math.max(size * bird.weight, 28);
      const w = side * Math.sqrt(outline.aspect);
      const h = side / Math.sqrt(outline.aspect);
      const gw = Math.max(1, Math.round(w / COLLAGE_CELL));
      const gh = Math.max(1, Math.round(h / COLLAGE_CELL));
      const cells = [];
      let bottom = 0;
      let sum = 0;
      for (let y = 0; y < gh; y++) {
        for (let x = 0; x < gw; x++) {
          const px = Math.min(outline.w - 1, Math.floor(((x + 0.5) / gw) * outline.w));
          const py = Math.min(outline.h - 1, Math.floor(((y + 0.5) / gh) * outline.h));
          if (outline.solid[py * outline.w + px]) {
            cells.push([x, y]);
            sum += x + 0.5;
            bottom = Math.max(bottom, y + 1);
          }
        }
      }
      // The name goes under the middle of the body, not of the picture: a long
      // tail would push it aside.
      const middle = cells.length ? sum / cells.length : gw / 2;
      if (bird.label) {
        const lw = Math.ceil(bird.label / COLLAGE_CELL);
        const left = Math.round(middle - lw / 2);
        for (let y = bottom; y < bottom + 5; y++) for (let x = left; x < left + lw; x++) cells.push([x, y]);
      }
      let spot;
      search: for (const [cx, cy] of spots) {
        const ox = cx - (gw >> 1);
        const oy = cy - (gh >> 1);
        for (const [x, y] of cells) {
          const gx = ox + x;
          const gy = oy + y;
          if (gx < 0 || gy < 0 || gx >= cols || gy >= rows || taken[gy * cols + gx]) continue search;
        }
        spot = [ox, oy];
        break;
      }
      if (!spot) return null;
      const box = { left: Infinity, top: Infinity, right: 0, bottom: 0 };
      for (const [x, y] of cells) {
        const gx = spot[0] + x;
        const gy = spot[1] + y;
        box.left = Math.min(box.left, gx);
        box.top = Math.min(box.top, gy);
        box.right = Math.max(box.right, gx + 1);
        box.bottom = Math.max(box.bottom, gy + 1);
        // Two cells of air around every bird and name.
        for (let ny = Math.max(0, gy - 2); ny <= Math.min(rows - 1, gy + 2); ny++) {
          for (let nx = Math.max(0, gx - 2); nx <= Math.min(cols - 1, gx + 2); nx++) taken[ny * cols + nx] = 1;
        }
      }
      placed.push({ bird, box, x: spot[0] * COLLAGE_CELL, y: spot[1] * COLLAGE_CELL, w, h,
        bottom: bottom * COLLAGE_CELL, middle: middle * COLLAGE_CELL });
    }
    return placed;
  };

  let low = 0;
  let high = Math.max(width, height);
  let best = place(0);
  if (!best) return false;
  for (let i = 0; i < 9; i++) {
    const size = (low + high) / 2;
    const found = place(size);
    if (found) {
      best = found;
      low = size;
    } else {
      high = size;
    }
  }
  const edge = (pick, side) => pick(...best.map((one) => one.box[side])) * COLLAGE_CELL;
  const dx = (width - edge(Math.min, "left") - edge(Math.max, "right")) / 2;
  const dy = (height - edge(Math.min, "top") - edge(Math.max, "bottom")) / 2;
  for (const { bird, x, y, w, h, bottom, middle } of best) {
    Object.assign(bird, { x: x + dx, y: y + dy, w, h, bottom, middle });
  }
  return true;
}

class BirdfyCollageCard extends BirdfyRecapCard {
  static getConfigElement() {
    return document.createElement("birdfy-collage-card-editor");
  }

  _defaults() {
    return COLLAGE_DEFAULTS;
  }

  _normalize(config) {
    config.period = String(config.period ?? "").trim() || COLLAGE_DEFAULTS.period;
    return config;
  }

  _titleKey() {
    return "collage_title";
  }

  _errorKey() {
    return "collage_error";
  }

  _request() {
    return { ...super._request(), type: "birdfy_connect/collage" };
  }

  connectedCallback() {
    super.connectedCallback();
    this._resize = new ResizeObserver(() => {
      const width = this._root?.querySelector(".flock")?.clientWidth;
      if (width && width !== this._width) this._arrange();
    });
    if (this._root) this._resize.observe(this._root.querySelector(".body"));
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._resize?.disconnect();
  }

  _build() {
    super._build();
    const body = this._root.querySelector(".body");
    // Outside the body, so a refresh doesn't interrupt a playing clip.
    this._detail = document.createElement("div");
    this._detail.className = "detail";
    this._detail.hidden = true;
    body.after(this._detail);
    body.addEventListener("click", (ev) => {
      const button = ev.target.closest("button[data-species]");
      const name = (ev.detail && button?.closest(".flock") && this._birdAt(ev)) || button?.dataset.species;
      if (name) this._select(name);
    });
    this._detail.addEventListener("click", (ev) => {
      if (ev.target.closest(".close")) this._select(undefined);
      else if (ev.target.closest(".play")) this._play();
    });
    this._resize?.observe(body);
  }

  _render() {
    super._render();
    if (!this._result) return;
    const selected = this._selected && this._result.species.find((one) => one.species === this._selected);
    if (this._selected && !selected) this._select(undefined);
    this._arrange();
  }

  _body(result) {
    const t = (key, vars) => recapLabel(this._hass, key, vars);
    const footer = this._footer(result.importing ? t("importing") : "");
    if (!result.species.length) return `<div class="empty">${recapEscape(t("no_species"))}</div>${footer}`;
    return `<div class="flock"></div><div class="rest"></div>${footer}`;
  }

  _count(entry) {
    const n = Number(entry.visits).toLocaleString(recapLanguage(this._hass));
    return recapLabel(this._hass, entry.visits === 1 ? "visit_one" : "visit_many", { n });
  }

  async _arrange() {
    const result = this._result;
    const waiting = result.species.filter((one) => one.art).map((one) => collageLoad(one.art));
    if (waiting.some((art) => art.outline === undefined)) {
      const flock = this._root.querySelector(".flock");
      if (flock) flock.innerHTML = `<div class="empty">${recapEscape(recapLabel(this._hass, "loading"))}</div>`;
      await Promise.all(waiting.map((art) => art.ready));
      if (this._result !== result) return;
    }
    const flock = this._root.querySelector(".flock");
    const width = flock?.clientWidth;
    if (!width) return; // not visible yet: the resize observer calls again
    this._width = width;
    const names = this._config.show_names !== false;
    const height = Math.round(width < 480 ? width * 0.95 : Math.min(width * 0.6, 600));
    const most = result.species[0].visits;
    const pen = document.createElement("canvas").getContext("2d");
    pen.font = `500 12px ${getComputedStyle(this).fontFamily || "sans-serif"}`;
    const birds = [];
    const rest = [];
    for (const entry of result.species) {
      const outline = entry.art && collageArt.get(entry.art)?.outline;
      // Frequent visitors are larger, but a single visit still shows well.
      if (outline) {
        birds.push({
          entry,
          outline,
          weight: Math.max(0.34, (entry.visits / most) ** 0.28),
          label: names ? pen.measureText(entry.species).width + 6 : 0,
        });
      } else {
        rest.push(entry);
      }
    }
    const fits = collageLayout(birds, width, height);
    if (!fits) rest.unshift(...birds.map((bird) => bird.entry));
    this._birds = fits ? birds : [];
    flock.style.height = this._birds.length ? `${height}px` : "0";
    flock.innerHTML = this._birds
      .map((bird) => {
        const name = recapEscape(bird.entry.species);
        const about = recapEscape(`${bird.entry.species}: ${this._count(bird.entry)}`);
        return (
          `<button data-species="${name}" title="${about}" aria-label="${about}" style="left:${bird.x}px;top:${bird.y}px;` +
          `width:${bird.w}px;height:${bird.h}px"><img alt="" crossorigin="anonymous" src="${ART_URL}${encodeURIComponent(bird.entry.art)}.webp">` +
          (names ? `<span style="top:${bird.bottom + 2}px;left:${bird.middle}px">${name}</span>` : "") +
          `</button>`
        );
      })
      .join("");
    this._root.querySelector(".rest").innerHTML = rest
      .map((entry) => `<button data-species="${recapEscape(entry.species)}">${recapEscape(entry.species)} · ${recapEscape(this._count(entry))}</button>`)
      .join("");
    this._mark();
  }

  // The bird under the pointer: the pictures' boxes overlap, the birds don't.
  _birdAt(ev) {
    const frame = this._root.querySelector(".flock").getBoundingClientRect();
    const hit = this._birds.find((bird) => {
      const x = Math.floor(((ev.clientX - frame.left - bird.x) / bird.w) * bird.outline.w);
      const y = Math.floor(((ev.clientY - frame.top - bird.y) / bird.h) * bird.outline.h);
      return x >= 0 && y >= 0 && x < bird.outline.w && y < bird.outline.h && bird.outline.solid[y * bird.outline.w + x];
    });
    return hit?.entry.species;
  }

  _mark() {
    for (const button of this._root.querySelectorAll("button[data-species]")) {
      button.setAttribute("aria-pressed", String(button.dataset.species === this._selected));
    }
  }

  async _select(name) {
    this._selected = name === this._selected ? undefined : name;
    this._mark();
    const entry = this._selected && this._result.species.find((one) => one.species === this._selected);
    this._detail.hidden = !entry;
    this._detail.innerHTML = "";
    if (!entry) return;
    this._visit = entry.last_visit;
    const t = (key, vars) => recapLabel(this._hass, key, vars);
    const when = new Date(entry.last_seen).toLocaleString(recapLanguage(this._hass), {
      year: "numeric", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit",
    });
    this._detail.innerHTML =
      `<div class="detail-head"><div><h3>${recapEscape(entry.species)}</h3><div class="muted">${recapEscape(this._count(entry))} · ${recapEscape(
        t("last_seen", { date: when })
      )}</div></div><button class="close" aria-label="${recapEscape(t("close"))}"><ha-icon icon="mdi:close"></ha-icon></button></div>` +
      `<div class="media"><div class="muted">${recapEscape(t("loading"))}</div></div>`;
    const visit = this._visit;
    const media = this._detail.querySelector(".media");
    const gone = () => {
      if (this._visit === visit) media.innerHTML = `<div class="muted">${recapEscape(t("photo_gone"))}</div>`;
    };
    try {
      const image = new Image();
      image.alt = entry.species;
      image.onerror = gone;
      image.onload = () => {
        if (this._visit !== visit) return;
        media.replaceChildren(image);
        media.insertAdjacentHTML(
          "beforeend",
          `<button class="play" aria-label="${recapEscape(t("play_video"))}"><ha-icon icon="mdi:play"></ha-icon></button>`
        );
      };
      image.src = await this._mediaUrl("photo", visit);
    } catch (e) {
      gone();
    }
  }

  // A signed link: an <img> or <video> can't send the login token itself.
  async _mediaUrl(kind, visit) {
    const signed = await this._hass.callWS({
      type: "auth/sign_path",
      path: `/api/birdfy_connect/${kind}/${encodeURIComponent(visit.serial)}/${encodeURIComponent(visit.id)}`,
      expires: 300,
    });
    return signed.path;
  }

  async _play() {
    const visit = this._visit;
    const media = this._detail.querySelector(".media");
    media.querySelector(".play")?.remove();
    const gone = () => {
      media.querySelector("video")?.remove();
      if (this._visit === visit && !media.querySelector(".muted")) {
        media.insertAdjacentHTML("beforeend", `<div class="muted">${recapEscape(recapLabel(this._hass, "video_gone"))}</div>`);
      }
    };
    try {
      const url = await this._mediaUrl("video", visit);
      if (this._visit !== visit) return;
      const video = document.createElement("video");
      Object.assign(video, { controls: true, autoplay: true, playsInline: true, onerror: gone, src: url });
      video.onloadeddata = () => media.querySelector("img")?.remove();
      media.append(video);
    } catch (e) {
      gone();
    }
  }

  _style() {
    return `
      .flock { position: relative; }
      .flock button { position: absolute; padding: 0; border: 0; background: none; cursor: pointer; font: inherit; }
      .flock img { display: block; width: 100%; height: 100%; transition: transform .2s ease; }
      .flock button:hover img, .flock button[aria-pressed="true"] img { transform: scale(1.04); }
      .flock button:focus-visible, .rest button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px;
        border-radius: 8px; }
      .flock span { position: absolute; transform: translateX(-50%); white-space: nowrap; font-size: 12px;
        font-weight: 500; line-height: 16px; color: var(--secondary-text-color); }
      .flock button[aria-pressed="true"] span { color: var(--primary-text-color); font-weight: 600; }
      .rest { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 12px; }
      .rest:empty { display: none; }
      .rest button { font: inherit; font-size: 13px; padding: 4px 10px; border-radius: 999px; cursor: pointer;
        color: var(--primary-text-color); background: var(--secondary-background-color); border: 1px solid var(--divider-color); }
      .rest button[aria-pressed="true"] { border-color: var(--primary-color); }
      .detail { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--divider-color); }
      .detail[hidden] { display: none; }
      .detail-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; }
      .detail h3 { font-size: 16px; margin: 0 0 2px; }
      .detail button { display: grid; place-items: center; border: 0; border-radius: 50%; cursor: pointer; }
      .close { width: 36px; height: 36px; flex: none; background: none; color: var(--secondary-text-color); }
      .media { position: relative; margin-top: 10px; }
      .media img, .media video { display: block; width: 100%; border-radius: 10px; }
      .media img + video { position: absolute; inset: 0; height: 100%; opacity: 0; }
      .play { position: absolute; top: calc(50% - 28px); left: calc(50% - 28px); width: 56px; height: 56px;
        background: rgba(0, 0, 0, .55); color: #fff; }
      @media (prefers-reduced-motion: reduce) { .flock img { transition: none; } }
    `;
  }
}

class BirdfyLifeListCard extends BirdfyHistoryCard {
  static getStubConfig() {
    return {};
  }

  static getConfigElement() {
    return document.createElement("birdfy-life-list-card-editor");
  }

  _defaults() {
    return LIFE_LIST_DEFAULTS;
  }

  _normalize(config) {
    if (!LIFE_LIST_SORTS.includes(config.sort)) config.sort = LIFE_LIST_DEFAULTS.sort;
    return config;
  }

  _fetchKey(config) {
    return config.entity || "";
  }

  _reconfigure(previous) {
    if (previous.sort !== this._config.sort) this._sort = this._config.sort;
  }

  _reset() {
    this._sort = this._config.sort;
  }

  _titleKey() {
    return "life_title";
  }

  _errorKey() {
    return "life_error";
  }

  _request() {
    return this._cameraRequest({ type: "birdfy_connect/life_list" });
  }

  _picked(select) {
    if (select.classList.contains("sort")) {
      this._sort = select.value;
      this._render();
    } else {
      this._serial = select.value;
      this._refresh();
    }
  }

  _pickerValue(select, result) {
    if (select.classList.contains("sort")) return this._sort;
    return this._serial !== undefined ? this._serial : result.serial || "";
  }

  _subtitle(result) {
    const count = result.species.length;
    const t = (key, vars) => recapLabel(this._hass, key, vars);
    const text = count === 1 ? t("life_count_one") : t("life_count", { n: Number(count).toLocaleString(recapLanguage(this._hass)) });
    const camera = this._cameraName(result);
    return camera ? `${text} · ${camera}` : text;
  }

  _body(result) {
    const t = (key, vars) => recapLabel(this._hass, key, vars);
    const lang = recapLanguage(this._hass);
    const num = (value) => Number(value || 0).toLocaleString(lang);
    const date = (iso) => new Date(iso).toLocaleDateString(lang, { year: "numeric", month: "short", day: "numeric" });
    // The number is the order of first sighting; it is only shown while the
    // list is in that order, from #1.
    const list = result.species.map((entry, index) => ({ ...entry, number: index + 1, last: Date.parse(entry.last_seen) }));
    const by = {
      newest: (a, b) => b.number - a.number,
      first: (a, b) => a.number - b.number,
      recent: (a, b) => b.last - a.last || a.number - b.number,
      count: (a, b) => b.visits - a.visits || a.number - b.number,
      name: (a, b) => a.species.localeCompare(b.species, lang),
    }[this._sort];
    list.sort(by);
    const numbered = this._sort === "first";
    const rows = list
      .map(
        (entry) =>
          `<div class="row">${numbered ? `<span class="number">${num(entry.number)}</span>` : ""}<div class="main"><div class="name">${recapEscape(
            entry.species
          )}</div>${
            this._config.show_dates !== false
              ? `<div class="muted">${recapEscape(t("first_seen", { date: date(entry.first_seen) }))} · ${recapEscape(
                  t("last_seen", { date: date(entry.last_seen) })
                )}</div>`
              : ""
          }</div><span class="visits">${recapEscape(
            entry.visits === 1 ? t("visit_one") : t("visit_many", { n: num(entry.visits) })
          )}</span></div>`
      )
      .join("");
    return (
      (rows ? `<div class="list">${rows}</div>` : `<div class="empty">${recapEscape(t("life_empty"))}</div>`) +
      this._footer(result.importing ? t("importing") : "")
    );
  }

  _pickers(result) {
    const t = (key) => recapLabel(this._hass, key);
    return [
      ...this._cameraPicker(result, t),
      {
        name: "sort",
        label: t("sort_picker"),
        options: LIFE_LIST_SORTS.map((sort) => recapOption(sort, t(`sort_${sort}`))).join(""),
      },
    ];
  }

  _style() {
    return `
      .header { margin-bottom: 10px; }
      .row { display: flex; align-items: center; gap: 12px; padding: 9px 0; border-bottom: 1px solid var(--divider-color); }
      .row:last-child { border-bottom: 0; }
      .row .muted { font-size: 12px; }
      .number { flex: none; min-width: 28px; height: 28px; padding: 0 4px; box-sizing: border-box; border-radius: 14px;
        display: grid; place-items: center; font-size: 12px; font-weight: 600; color: var(--primary-color);
        background: color-mix(in srgb, var(--primary-color) 12%, transparent); }
      .main { flex: 1; min-width: 0; }
      .name { font-size: 14px; font-weight: 500; color: var(--primary-text-color); overflow-wrap: anywhere; }
      .visits { flex: none; font-size: 13px; color: var(--secondary-text-color); }
      .footer { margin-top: 12px; }
    `;
  }
}

// The cards' visual editors: ha-form with selectors, so nobody needs YAML.
class BirdfyHistoryCardEditor extends HTMLElement {
  _customPeriod() {
    return undefined;
  }

  setConfig(config) {
    // Empty YAML values ("period:") show as the default.
    this._config = Object.fromEntries(
      Object.entries(config || {}).filter(([, value]) => value !== "" && value !== null && value !== undefined)
    );
    if ("period" in this._config) this._config.period = recapPeriod(this._config.period);
    this._dataChanged = true;
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  _render() {
    if (!this._hass || !this._config) return;
    const defaults = this._defaults();
    if (!this._form) {
      const labels = this._labels();
      this._form = document.createElement("ha-form");
      this._form.computeLabel = (schema) => recapLabel(this._hass, labels[schema.name] || schema.name);
      this._form.addEventListener("value-changed", (ev) => {
        ev.stopPropagation();
        const value = { ...ev.detail.value };
        // Keep the YAML short: drop empty and default values.
        for (const key of Object.keys(value)) {
          if (value[key] === "" || value[key] === undefined || value[key] === null) delete value[key];
          else if (key in defaults && value[key] === defaults[key]) delete value[key];
        }
        this._config = value;
        this.dispatchEvent(new CustomEvent("config-changed", { detail: { config: value }, bubbles: true, composed: true }));
      });
      this.appendChild(this._form);
    }
    this._form.hass = this._hass;
    // The schema only changes with the language (or a month or year set in YAML).
    const schemaKey = `${recapLanguage(this._hass)}|${this._customPeriod() || ""}`;
    if (schemaKey !== this._schemaKey) {
      this._schemaKey = schemaKey;
      this._form.schema = this._schema();
    }
    if (this._dataChanged) {
      this._dataChanged = false;
      this._form.data = { ...defaults, ...this._config };
    }
  }
}

const BIRDFY_HISTORY_CAMERA_FIELD = {
  name: "entity",
  selector: { entity: { domain: "camera", integration: "birdfy_connect" } },
};

class BirdfyRecapCardEditor extends BirdfyHistoryCardEditor {
  _customPeriod() {
    const period = this._config.period;
    return period && !RECAP_PERIODS.includes(period) ? period : undefined;
  }

  _defaults() {
    return RECAP_DEFAULTS;
  }

  _labels() {
    return {
      title: "editor_title",
      entity: "editor_entity",
      period: "editor_period",
      stats_layout: "editor_layout",
      show_today: "editor_today",
      show_species: "editor_species",
      show_new_species: "editor_new",
      show_hours: "editor_hours",
    };
  }

  _schema() {
    const t = (key) => recapLabel(this._hass, key);
    const periods = RECAP_PERIODS.map((p) => ({ value: p, label: t(p) }));
    // A month or year set in YAML ("2026-11", "2026") stays selectable.
    const custom = this._customPeriod();
    if (custom) periods.push({ value: custom, label: custom });
    return [
      { name: "title", selector: { text: {} } },
      BIRDFY_HISTORY_CAMERA_FIELD,
      { name: "period", required: true, selector: { select: { mode: "dropdown", options: periods } } },
      {
        name: "stats_layout",
        required: true,
        selector: {
          select: {
            mode: "dropdown",
            options: [
              { value: "row", label: t("layout_row") },
              { value: "column", label: t("layout_column") },
            ],
          },
        },
      },
      { name: "show_today", selector: { boolean: {} } },
      { name: "show_species", selector: { boolean: {} } },
      { name: "show_new_species", selector: { boolean: {} } },
      { name: "show_hours", selector: { boolean: {} } },
    ];
  }
}

class BirdfyCollageCardEditor extends BirdfyRecapCardEditor {
  _defaults() {
    return COLLAGE_DEFAULTS;
  }

  _labels() {
    return { title: "editor_title", entity: "editor_entity", period: "editor_period", show_names: "editor_names" };
  }

  _schema() {
    const shared = super._schema().filter((field) => ["title", "entity", "period"].includes(field.name));
    return [...shared, { name: "show_names", selector: { boolean: {} } }];
  }
}

class BirdfyLifeListCardEditor extends BirdfyHistoryCardEditor {
  _defaults() {
    return LIFE_LIST_DEFAULTS;
  }

  _labels() {
    return { title: "editor_title", entity: "editor_entity", sort: "editor_sort", show_dates: "editor_dates" };
  }

  _schema() {
    const t = (key) => recapLabel(this._hass, key);
    return [
      { name: "title", selector: { text: {} } },
      BIRDFY_HISTORY_CAMERA_FIELD,
      {
        name: "sort",
        required: true,
        selector: { select: { mode: "dropdown", options: LIFE_LIST_SORTS.map((s) => ({ value: s, label: t(`sort_${s}`) })) } },
      },
      { name: "show_dates", selector: { boolean: {} } },
    ];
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

defineElement("birdfy-life-list-card-editor", BirdfyLifeListCardEditor);
if (!customElements.get("birdfy-life-list-card")) {
  defineElement("birdfy-life-list-card", BirdfyLifeListCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-life-list-card",
    name: "Birdfy life list",
    description: "Every species seen, with visits and first and last sighting, for one camera or all cameras.",
    preview: true,
  });
}
defineElement("birdfy-recap-card-editor", BirdfyRecapCardEditor);
if (!customElements.get("birdfy-recap-card")) {
  defineElement("birdfy-recap-card", BirdfyRecapCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-recap-card",
    name: "Birdfy recap",
    description: "Visits, species and new species of a period, for one camera or all cameras.",
    preview: true,
  });
}
defineElement("birdfy-collage-card-editor", BirdfyCollageCardEditor);
if (!customElements.get("birdfy-collage-card")) {
  defineElement("birdfy-collage-card", BirdfyCollageCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-collage-card",
    name: "Birdfy collage",
    description: "An illustration of every species seen in a period, larger the more often it came.",
    preview: true,
  });
}
