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
python scripts/publish_ha_addons_branch.py --push-origin
```

That refreshes private `ha-addons`. With repo secret **`CAP_HA_ADDONS_TOKEN`** (PAT, Contents: write on `cap-ha-addons`), GitHub Actions auto-publishes public [`kc5uvc/cap-ha-addons`](https://github.com/kc5uvc/cap-ha-addons) on every `ha-addons` push (workflow under `.github/workflows/` in this add-ons tree).

Optional direct public push (laptop or Cursor secret `CAP_HA_ADDONS_TOKEN`):

```bash
python scripts/publish_ha_addons_branch.py --push-public
```

Then in HA: **Settings → Add-ons → Add-on store → ⋮ → Check for updates** → update **CAP Edge**.  
Remove any leftover local `/addons/cap_edge` so the Store version is not shadowed.
