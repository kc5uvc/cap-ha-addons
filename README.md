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
# From a machine that can push BOTH private CAP and public cap-ha-addons:
python scripts/sync_ha_addon_edge.py
python scripts/publish_ha_addons_branch.py --push-origin --push-public
```

That refreshes private `ha-addons` and force-pushes public [`kc5uvc/cap-ha-addons`](https://github.com/kc5uvc/cap-ha-addons) `main`.

**Cloud agents** can push `origin/ha-addons` but usually **cannot** push the public store (403). After an Edge version bump, either:

1. Run the publish command above on your laptop, or  
2. Add repo secret `CAP_HA_ADDONS_TOKEN` (PAT with write on `cap-ha-addons`) so `.github/workflows/publish-ha-addons.yml` can publish on every `ha-addons` push / manual dispatch.

Then in HA: **Settings → Add-ons → Add-on store → ⋮ → Check for updates** → update **CAP Edge**.  
Remove any leftover local `/addons/cap_edge` so the Store version is not shadowed.
