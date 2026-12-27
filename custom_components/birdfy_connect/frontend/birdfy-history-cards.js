/*
 * Birdfy visit history cards for Home Assistant. Both read the integration's
 * visit history, so they include imported earlier visits, for one camera or
 * all cameras together. Labels follow the user's language.
 *
 * Recap card (custom:birdfy-recap-card): visits, species and active days of
 * a period, with new species, visits by time of day and a species breakdown
 * (birdfy_connect/recap).
 *
 *   type: custom:birdfy-recap-card
 *   entity: camera.feeder_live_view   # optional: one camera (default: all)
 *   period: this_month                # today, yesterday, this_week, this_month,
 *                                     # last_month, this_year, all, a month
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
 */

const RECAP_REFRESH_MS = 10 * 60 * 1000;
const RECAP_PERIODS = ["today", "yesterday", "this_week", "this_month", "last_month", "this_year", "all"];
const RECAP_WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];

const RECAP_LABELS = {
  en: {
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
    } else if (period === "this_week") {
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

if (!customElements.get("birdfy-life-list-card-editor")) {
  customElements.define("birdfy-life-list-card-editor", BirdfyLifeListCardEditor);
}
if (!customElements.get("birdfy-life-list-card")) {
  customElements.define("birdfy-life-list-card", BirdfyLifeListCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-life-list-card",
    name: "Birdfy life list",
    description: "Every species seen, with visits and first and last sighting, for one camera or all cameras.",
    preview: true,
  });
}
if (!customElements.get("birdfy-recap-card-editor")) {
  customElements.define("birdfy-recap-card-editor", BirdfyRecapCardEditor);
}
if (!customElements.get("birdfy-recap-card")) {
  customElements.define("birdfy-recap-card", BirdfyRecapCard);
  window.customCards = window.customCards || [];
  window.customCards.push({
    type: "birdfy-recap-card",
    name: "Birdfy recap",
    description: "Visits, species and new species of a period, for one camera or all cameras.",
    preview: true,
  });
}
