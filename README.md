# CAP Access — Home Assistant add-ons

Public **Supervisor store** tree for Cloud Access Pro Edge (CAP Home / HAOS).

Private CAP application source stays in a separate private repo. This repository contains **only** what Home Assistant needs to install and update the add-on.

## Add to Home Assistant

**Settings → Add-ons → Add-on store → ⋮ → Repositories** → add:

```text
https://github.com/kc5uvc/cap-ha-addons
```

Then install **CAP Edge**. Later: **Check for updates** → **Update**.

Remove any leftover local copy under `/addons/cap_edge` so the Store version is not shadowed.

## Maintainers (from the private CAP repo)

```bash
python scripts/sync_ha_addon_edge.py
python scripts/publish_ha_addons_branch.py --push-public
```

That refreshes this repo’s `main` from `integrations/homeassistant/addons/`.
