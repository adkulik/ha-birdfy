# Birdfy for Home Assistant

A Home Assistant custom integration (domain `birdfy_connect`) for Birdfy bird feeder cameras made by Netvue. It turns bird visits into entities: species, time, photo, daily and total counts, and a live view. It is distributed through HACS.

The Birdfy cloud API is not public. `api.py` follows what the community has reverse-engineered, so responses can differ between camera models and can change without notice. Code that reads them must cope with missing or unexpected fields.

## Layout

- `custom_components/birdfy_connect/`: the integration. `api.py` talks to the cloud, `coordinator.py` polls it, the platform files (`sensor.py`, `camera.py`, `event.py`, ...) create entities.
- `custom_components/birdfy_connect/frontend/`: the dashboard cards, plain JavaScript without a build step.
- `custom_components/birdfy_connect/species_names/`: generated, gzipped species name tables. Do not edit or review them by hand.
- `tests/`: pytest tests built on `pytest-homeassistant-custom-component`.

## Rules for changes

- Everything on the event loop is async. Blocking work (files, image handling, gzip) goes through `hass.async_add_executor_job`.
- Texts live in `strings.json` and are mirrored in `translations/en.json` and `translations/hu.json`. Keep all three in step.
- A release is a new `version` in `manifest.json`. The minimum Home Assistant version is in `hacs.json`; do not use newer APIs without raising it.
- Entities that not every camera has (siren, light, second lens) must only be created when the camera supports them.
- Checks that must pass: `pip install -r requirements_test.txt && pytest -q`, plus the hassfest and HACS validations in `.github/workflows/validate.yml`.

## When you review a pull request

- Look for real defects first: wrong behaviour, unhandled `unavailable` / `unknown` / missing values, blocking I/O in the event loop, exceptions that would break setup or an update, and secrets (passwords, tokens, API keys, coordinates) that reach logs or diagnostics.
- Say what breaks and for whom. Skip style remarks that a formatter or linter would settle.
- Check that every user-visible text has both an English and a Hungarian version, and that the two say the same thing.
- If a change alters behaviour that the README describes, the README must change in the same pull request.
- Do not ask for new dependencies, new configuration options or wider refactors unless the change needs them.
- Diagnostics (`diagnostics.py`) must redact account data, tokens and device identifiers.
