"""Config flow for Birdfy."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import archive_options, archive_storage
from .api import BirdfyApi, BirdfyAuthError, BirdfyError, hash_password
from .const import (
    CONF_HISTORY_DAYS,
    CONF_PASSWORD_HASH,
    CONF_SCAN_INTERVAL,
    CONF_SPECIES_LANGUAGE,
    CONF_UDID,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
    SETUP_WARNING_FREE_SPACE,
)
from .species import available_languages

if TYPE_CHECKING:
    from .archive import MediaArchive

_LOGGER = logging.getLogger(__name__)

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))



HISTORY_CHOICES = ["0", "7", "14", "30", "all"]

HISTORY_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=HISTORY_CHOICES,
        translation_key="history_days",
        mode=SelectSelectorMode.DROPDOWN,
    )
)


def _history_choice(days: int) -> str:
    """Option value for a stored import range; -1 means all available visits.

    Birdfy serves about a month of events, so a longer stored range (from an
    earlier choice list) is shown as all available visits.
    """
    if days == -1 or days > 30:
        return "all"
    return str(days) if str(days) in HISTORY_CHOICES else "0"


def _history_days(choice: str | None) -> int:
    if choice == "all":
        return -1
    try:
        return int(choice or 0)
    except ValueError:
        return 0

class BirdfyConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Birdfy."""

    VERSION = 1

    async def _async_try_login(
        self, email: str, password: str, udid: str
    ) -> tuple[str | None, str | None, int]:
        """Return (password_hash, user_id, device_count) or set an error key."""
        password_hash = hash_password(password)
        api = BirdfyApi(async_get_clientsession(self.hass), email, password_hash, udid)
        await api.async_login()
        devices = await api.async_get_devices()
        return password_hash, api.user_id, len(devices)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            udid = f"android-{uuid.uuid4()}"
            try:
                password_hash, user_id, count = await self._async_try_login(
                    email, user_input[CONF_PASSWORD], udid
                )
            except BirdfyAuthError:
                errors["base"] = "invalid_auth"
            except BirdfyError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during Birdfy login")
                errors["base"] = "unknown"
            else:
                if count == 0:
                    errors["base"] = "no_devices"
                else:
                    await self.async_set_unique_id(str(user_id))
                    self._abort_if_unique_id_configured()
                    # Choosing the range here keeps the total unknown from the start,
                    # so long-term statistics begin at the imported total.
                    return self.async_create_entry(
                        title=email,
                        data={
                            CONF_EMAIL: email,
                            CONF_PASSWORD_HASH: password_hash,
                            CONF_UDID: udid,
                        },
                        options={CONF_HISTORY_DAYS: _history_days(user_input.get(CONF_HISTORY_DAYS))},
                    )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_EMAIL, default=(user_input or {}).get(CONF_EMAIL, "")
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
                vol.Optional(
                    CONF_HISTORY_DAYS, default=(user_input or {}).get(CONF_HISTORY_DAYS, "0")
                ): HISTORY_SELECTOR,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                password_hash, user_id, _ = await self._async_try_login(
                    entry.data[CONF_EMAIL], user_input[CONF_PASSWORD], entry.data[CONF_UDID]
                )
            except BirdfyAuthError:
                errors["base"] = "invalid_auth"
            except BirdfyError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected error during Birdfy login")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(str(user_id))
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD_HASH: password_hash}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return BirdfyOptionsFlow()


class BirdfyOptionsFlow(OptionsFlow):
    """Options: a menu of General, Photos, Videos and Delete saved media."""

    def __init__(self) -> None:
        self._kind: str | None = None
        self._base: dict[str, Any] | None = None  # the options when a page was opened
        self._draft: dict[str, Any] | None = None  # a page's choices, shown again after Back
        self._result: dict[str, Any] | None = None  # choices waiting for a confirmation
        self._move: Path | None = None  # the old location, once moving its files is chosen
        self._move_source: Path | None = None
        # The cameras the deletion preview counted, and the location being moved from.
        # The cameras this page's checks (move, deletion preview) counted: checked again
        # just before saving, so one that came to the account meanwhile is counted too.
        self._page_cameras: frozenset[str] | None = None
        self._placeholders: dict[str, str] = {}
        self._previewed: dict[str, tuple[str, list[str]]] = {}
        self._warned: set[tuple[str, str, str]] = set()
        self._error: str | None = None
        self._deleting: list[str] | None = None
        self._delete_collection = False
        self._general: dict[str, Any] | None = None  # the General choices as the form showed them

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        menu = ["general", "photos", "videos", "delete_media"]
        if self._moves():
            menu.append("stop_move")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            if (archive := self._archive()) and archive._move_requested:
                return self.async_abort(reason="settings_changed")  # another window is moving media
            chosen = {
                CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                CONF_SPECIES_LANGUAGE: user_input[CONF_SPECIES_LANGUAGE],
                CONF_HISTORY_DAYS: _history_days(user_input.get(
                    CONF_HISTORY_DAYS, _history_choice(self.config_entry.options.get(CONF_HISTORY_DAYS, 0))
                )),
            }
            shown = self._general or {}
            # Only what this form changed: another window may have saved the rest meanwhile.
            changed = {key: value for key, value in chosen.items() if key not in shown or shown[key] != value}
            return self.async_create_entry(data={**self.config_entry.options, **changed})
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        language = self.config_entry.options.get(CONF_SPECIES_LANGUAGE, "auto")
        available = await self.hass.async_add_executor_job(available_languages)
        languages = [
            SelectOptionDict(value="auto", label="Same as Home Assistant"),
            SelectOptionDict(value="en", label="English (as Birdfy sends them)"),
        ] + [
            SelectOptionDict(value=code, label=native)
            for code, native in sorted(available.items(), key=lambda kv: kv[1].casefold())
        ]
        if language not in ("auto", "en") and language not in available:
            language = "auto"
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=10,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(CONF_SPECIES_LANGUAGE, default=language): SelectSelector(
                    SelectSelectorConfig(
                        options=languages,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                vol.Optional(CONF_HISTORY_DAYS, default=_history_choice(self.config_entry.options.get(CONF_HISTORY_DAYS, 0))): HISTORY_SELECTOR,
            }
        )
        self._general = {
            CONF_SCAN_INTERVAL: int(current),
            CONF_SPECIES_LANGUAGE: language,
            CONF_HISTORY_DAYS: _history_days(_history_choice(self.config_entry.options.get(CONF_HISTORY_DAYS, 0))),
        }
        return self.async_show_form(step_id="general", data_schema=schema)

    # Photos and videos -----------------------------------------------------------------

    def _options(self) -> dict[str, Any]:
        # Even while Birdfy isn't running, the media folder is the one Home Assistant uses.
        archive_storage.set_media_folder(self.hass.config.media_dirs.get("local"))
        return archive_options.current(self.config_entry.options)

    async def _cameras(self) -> frozenset[str] | None:
        """This account's camera folders: only their files are counted, moved or deleted.

        None (every camera's) while it isn't running: its cameras aren't known then, so
        what new limits would delete is never understated.
        """
        if (archive := self._archive()) is not None:
            return await archive.async_own_cameras()
        return None

    def _archive(self) -> MediaArchive | None:
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return None
        return getattr(getattr(entry, "runtime_data", None), "archive", None)

    def _moves(self) -> dict[str, dict[str, Any]]:
        archive = self._archive()
        if archive is None:
            return {}
        return {kind: move for kind in ("photo", "video") if (move := archive.active_move(kind))}

    async def async_step_photos(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._page("photo", user_input)

    async def async_step_videos(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._page("video", user_input)

    async def _page(self, kind: str, user_input: dict[str, Any] | None) -> ConfigFlowResult:
        if self._base is None or self._kind != kind:
            self._base, self._kind, self._draft = self._options(), kind, None
        settings = self._draft or self._base
        self._draft = None
        errors = {"base": self._error} if self._error else {}
        self._error = None
        if user_input is not None:
            names = archive_options.keys(kind)
            try:
                result = archive_options.parse(kind, settings, user_input)
            except ValueError:
                errors["base"] = "invalid_choice"
            else:
                location = result[names["location"]]
                mounts = await archive_options.network_storage(self.hass)
                if location and location not in mounts and location != self._base[names["location"]]:
                    # Not listed (or the list can't be read now): its use can't be told.
                    errors["base"] = "storage_not_found"
                    settings = {**result, names["location"]: settings[names["location"]]}
                    return await self._show_page(kind, settings, errors, storage_name=location)
                if location and mounts.get(location, "media") != "media" and (
                        result[names["save"]] or location != self._base[names["location"]]):
                    # (Saving can still be turned off where it was.)
                    # Listed so it can be found, but it must be set up for Media to be used.
                    errors["base"] = "storage_not_media"
                    settings = {**result, names["location"]: settings[names["location"]]}
                    return await self._show_page(kind, settings, errors, storage_name=location)
                free = await self.hass.async_add_executor_job(
                    archive_options.free_space, archive_options.root(kind, location))
                if result[names["save"]] and not location and free is None:
                    # No media folder (a container without /media), or it can't be written to.
                    return await self._show_page(kind, result, {"base": "no_media_folder"})
                chosen = location != self._base[names["location"]] or (
                    result[names["save"]] and not self._base[names["save"]])
                warning = None
                if chosen and result[names["save"]]:
                    if free is not None and free < SETUP_WARNING_FREE_SPACE:
                        warning = "low_free_space"
                    elif location and free is not None and archive_options.at_minimum(kind, result):
                        # On a roomy share the smallest limits mostly aren't needed.
                        warning = "share_limits"
                if warning and (kind, location, warning) not in self._warned:
                    self._warned.add((kind, location, warning))  # once: Submit again keeps the choices
                    return await self._show_page(kind, result, {"base": warning})
                return await self._after_page(kind, result)
        return await self._show_page(kind, settings, errors)

    async def _show_page(
        self, kind: str, settings: dict[str, Any], errors: dict[str, str], storage_name: str = "",
    ) -> ConfigFlowResult:
        mounts = await archive_options.network_storage(self.hass)
        free = await self.hass.async_add_executor_job(archive_options.free_by_location, kind, mounts)
        location = settings[archive_options.keys(kind)["location"]]
        space = free.get(location)
        if location not in free:
            space = await self.hass.async_add_executor_job(
                archive_options.free_space, archive_options.root(kind, location))
        translations = await async_get_translations(self.hass, self.hass.config.language, "exceptions", {DOMAIN})
        not_media = translations.get(f"component.{DOMAIN}.exceptions.archive_not_media.message", "not Media")
        local = translations.get(f"component.{DOMAIN}.exceptions.archive_local.message", "Home Assistant")
        return self.async_show_form(
            step_id=f"{kind}s",
            data_schema=archive_options.schema(kind, settings, mounts, free, not_media, local),
            errors=errors,
            description_placeholders={
                "location": location or local,
                "free": archive_options.size_text(space) if space is not None else "–",
                "storage": storage_name,
            },
        )

    async def _local_name(self) -> str:
        """The media folder's name, as the notifications show it."""
        translations = await async_get_translations(self.hass, self.hass.config.language, "exceptions", {DOMAIN})
        return translations.get(f"component.{DOMAIN}.exceptions.archive_local.message", "Home Assistant")

    async def _back(self, kind: str, settings: dict[str, Any]) -> ConfigFlowResult:
        self._draft, self._move, self._result = settings, None, None
        return await self._page(kind, None)

    async def _after_page(self, kind: str, result: dict[str, Any]) -> ConfigFlowResult:
        self._page_cameras = await self._cameras()
        names = archive_options.keys(kind)
        current = self._options()
        archive = self._archive()
        moving = archive.active_move(kind) if archive else None
        changed_location = result[names["location"]] != current[names["location"]]
        if moving:
            if changed_location:
                # One move at a time: the location stays until it's done or stopped.
                self._error = "move_in_progress"
                return await self._back(kind, {**result, names["location"]: current[names["location"]]})
            return await self._check_limits(kind, result, Path(moving["from"]))
        if changed_location:
            source = archive_options.root(kind, current[names["location"]])
            info = await self.hass.async_add_executor_job(partial(
                archive_options.move_preview, kind, source, result[names["location"]], cameras=self._page_cameras))
            local = await self._local_name()
            old = current[names["location"]] or local
            new = result[names["location"]] or local
            if info and info.get("unreadable"):
                self._result, self._move_source = result, source
                self._placeholders = {"old": old, "place": old}
                return await self.async_step_move_unreadable()
            if info and archive is None:
                # Moving needs Birdfy running: the files can still be left where they are.
                self._result, self._move_source = result, source
                self._placeholders = {"old": old, "count": f"{info['count']:,}"}
                return await self.async_step_move_not_running()
            if info and info["free"] is None:
                self._result, self._move_source = result, source
                self._placeholders = {"old": old, "place": new}
                return await self.async_step_move_unreadable()
            if info:
                self._result, self._move_source = result, source
                self._placeholders = {
                    "count": f"{info['count']:,}",
                    "size": archive_options.size_text(info["size"]),
                    "old": old,
                    "new": new,
                    "free": archive_options.size_text(info["free"]) if info["free"] is not None else "–",
                }
                if not info["room"]:
                    return await self.async_step_move_no_room()
                return await self.async_step_move_files()
        return await self._check_limits(kind, result, None)

    # The confirmation menus, shown from what the page left in self._result.

    async def async_step_move_files(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="move_files", menu_options=["move_now", "move_leave", "move_back"],
                                    description_placeholders=self._placeholders)

    async def async_step_move_no_room(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="move_no_room", menu_options=["move_leave", "move_back"],
                                    description_placeholders=self._placeholders)

    async def async_step_move_not_running(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="move_not_running", menu_options=["move_leave", "move_back"],
                                    description_placeholders=self._placeholders)

    async def async_step_move_unreadable(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="move_unreadable", menu_options=["move_leave", "move_back"],
                                    description_placeholders=self._placeholders)

    async def async_step_confirm_limits(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="confirm_limits", menu_options=["apply_limits", "cancel_limits"],
                                    description_placeholders=self._placeholders)

    async def async_step_companion_photos(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="companion_photos", menu_options=["companion_continue", "companion_back"])

    async def async_step_companion_videos(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="companion_videos", menu_options=["companion_continue", "companion_back"])

    async def async_step_move_now(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        self._move = self._move_source
        return await self._check_limits(self._kind, self._result, self._move)

    async def async_step_move_leave(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        self._move = None
        return await self._check_limits(self._kind, self._result, None)

    async def async_step_move_back(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        return await self._back(self._kind, self._result)

    async def _check_limits(self, kind: str, result: dict[str, Any], moving_from: Path | None) -> ConfigFlowResult:
        """Ask first when the new limits would permanently delete saved files."""
        if not archive_options.stricter(kind, result, self._options()):
            return await self._check_companion(kind, result)
        cameras = self._page_cameras if self._page_cameras is not None else await self._cameras()
        preview = await self.hass.async_add_executor_job(partial(
            archive_options.deletion_preview, kind, result, moving_from, cameras=cameras))
        if preview is None:
            self._error = "storage_unreadable"  # what would be deleted can't be told
            return await self._back(kind, result)
        count, size = preview
        if not count:
            return await self._check_companion(kind, result)
        self._result = result
        self._placeholders = {"count": f"{count:,}", "size": archive_options.size_text(size)}
        return await self.async_step_confirm_limits()

    async def async_step_apply_limits(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        return await self._check_companion(self._kind, self._result)

    async def async_step_cancel_limits(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        return await self._back(self._kind, self._result)

    async def _check_companion(self, kind: str, result: dict[str, Any]) -> ConfigFlowResult:
        """Birdfy Local Archive saving the same media: say so before saving it twice."""
        save = archive_options.keys(kind)["save"]
        if result[save] and not self._options()[save] and archive_options.companion_saving(self.hass, kind):
            self._result = result
            return await (self.async_step_companion_photos() if kind == "photo"
                          else self.async_step_companion_videos())
        return await self._save(kind, result)

    async def async_step_companion_continue(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        return await self._save(self._kind, self._result)

    async def async_step_companion_back(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._result is None or self._kind is None:
            return self.async_abort(reason="nothing_to_confirm")
        return await self._back(self._kind, self._result)

    async def _save(self, kind: str, result: dict[str, Any]) -> ConfigFlowResult:
        """Save what this page changed on top of the options as they are now.

        If this kind's options were changed elsewhere since the page opened, what was
        checked here (the deletion preview, the move) may no longer hold: nothing is saved.
        """
        if self._page_cameras is not None:
            cameras, self._page_cameras = self._page_cameras, None
            archive = self._archive()
            moving = archive is not None and (archive._move_requested or archive.active_move(kind))
            if not moving and await self._cameras() != cameras:
                # A camera came to (or left) this account since the checks: check again
                # (a move under way already takes each camera's files as it goes).
                return await self._after_page(kind, result)
        fresh = self._options()
        base = self._base or fresh
        changed = {key: value for key, value in result.items() if base.get(key) != value}
        mine = set(changed) | {key for key in fresh if archive_options.belongs(key, kind)}
        archive = self._archive()
        if any(fresh.get(key) != base.get(key) for key in mine) or (archive and archive._move_requested):
            return self.async_abort(reason="settings_changed")
        options = {**self.config_entry.options, **changed}
        if self._move is not None:
            source, self._move = self._move, None
            location = archive_options.keys(kind)["location"]
            if archive is None or archive_options.root(kind, fresh[location]) != source or not (
                await archive.async_request_move(kind, source, archive_options.root(kind, options[location]))
            ):
                return self.async_abort(reason="settings_changed")
            # Another window may have saved meanwhile: keep what it saved, too.
            options = {**self.config_entry.options, **changed}
        return self.async_create_entry(data=options)

    # Moves and deleting ------------------------------------------------------------------

    async def async_step_stop_move(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        moves = self._moves()
        if not moves:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(
            step_id="stop_move", menu_options=["stop_move_now", "stop_move_back"],
            description_placeholders={"moved": f"{sum(move['moved'] for move in moves.values()):,}"},
        )

    async def async_step_stop_move_now(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        archive = self._archive()
        if archive is None:
            return self.async_abort(reason="not_loaded")
        stopped = [kind for kind in self._moves() if await archive.async_cancel_move(kind)]
        return self.async_abort(reason="move_stopped" if stopped else "move_finished")

    async def async_step_stop_move_back(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self.async_step_init()

    async def async_step_delete_media(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose which saved media to delete permanently."""
        if self._archive() is None:
            return self.async_abort(reason="not_loaded")
        settings = self._options()
        cameras = await self._cameras()
        saved = {
            kind: await self.hass.async_add_executor_job(
                partial(archive_options.saved_amount, kind, settings, cameras=cameras))
            for kind in ("photo", "video")
        }
        kept = {
            kind: await self.hass.async_add_executor_job(
                partial(archive_options.saved_amount, kind, settings, cameras=cameras, collection=True))
            for kind in ("photo", "video")
        }
        amounts = saved
        errors: dict[str, str] = {}
        if user_input is not None:
            ticked = [kind for kind in ("photo", "video") if user_input.get(f"delete_{kind}s")]
            collection = bool(user_input.get("delete_collection"))
            if collection:
                # The Collection's files too: counted and deleted along with the others.
                amounts = {
                    kind: None if saved[kind] is None or kept[kind] is None else (
                        saved[kind][0] + kept[kind][0], saved[kind][1] + kept[kind][1], saved[kind][2],
                        saved[kind][3] + kept[kind][3])
                    for kind in ("photo", "video")
                }
            if not ticked:
                errors["base"] = "nothing_selected"
            elif any(kind in self._moves() for kind in ticked):
                errors["base"] = "delete_while_moving"
            elif any(amounts[kind] is None for kind in ticked):
                errors["base"] = "delete_unreadable"
            elif not any(amounts[kind][0] for kind in ticked):
                errors["base"] = "nothing_to_delete"
            else:
                self._deleting = [kind for kind in ticked if amounts[kind][0]]
                self._delete_collection = collection
                # Exactly the files counted here are deleted, and only at this location.
                self._previewed = {kind: (amounts[kind][2], amounts[kind][3]) for kind in self._deleting}
                self._placeholders = {f"{kind}s": _amount(amounts[kind][:2] if kind in self._deleting else (0, 0))
                                      for kind in ("photo", "video")}
                return await self.async_step_confirm_delete()
        return self.async_show_form(
            step_id="delete_media",
            data_schema=vol.Schema({
                vol.Required("delete_photos", default=False): BooleanSelector(),
                vol.Required("delete_videos", default=False): BooleanSelector(),
                vol.Required("delete_collection", default=False): BooleanSelector(),
            }),
            errors=errors,
            description_placeholders={
                **{f"{kind}s": _amount(saved[kind] and saved[kind][:2]) for kind in ("photo", "video")},
                **{f"collection_{kind}s": _amount(kept[kind] and kept[kind][:2]) for kind in ("photo", "video")},
            },
        )

    async def async_step_confirm_delete(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if not self._deleting:
            return self.async_abort(reason="nothing_to_confirm")
        return self.async_show_menu(step_id="confirm_delete", menu_options=["delete_now", "delete_cancel"],
                                    description_placeholders=self._placeholders)

    async def async_step_delete_cancel(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._deleting = None
        return await self.async_step_delete_media()

    async def async_step_delete_now(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if not self._deleting:
            return self.async_abort(reason="nothing_to_confirm")
        kinds, self._deleting = self._deleting, None
        archive = self._archive()
        if archive is None:
            return self.async_abort(reason="not_loaded")
        results = await archive.async_delete_media(kinds, self._previewed, self._delete_collection)
        if any(result["status"] in ("changed", "moving") for result in results.values()):
            return self.async_abort(reason="delete_changed")  # nothing was deleted
        placeholders = {f"{kind}s": _amount((results[kind]["count"], results[kind]["bytes"]) if kind in results
                                            else (0, 0)) for kind in ("photo", "video")}
        if not any(result["count"] for result in results.values()):
            return self.async_abort(reason="media_not_deleted")
        if any(result["status"] != "done" for result in results.values()):
            return self.async_abort(reason="media_partly_deleted", description_placeholders=placeholders)
        return self.async_abort(reason="media_deleted", description_placeholders=placeholders)


def _amount(amount: tuple[int, int] | None) -> str:
    """"1,234 · 2.1 GB" for a number of files, "0" for none, "–" when unreadable."""
    if amount is None:
        return "–"
    count, size = amount
    return f"{count:,} · {archive_options.size_text(size)}" if count else "0"
