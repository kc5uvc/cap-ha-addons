# CAP Edge (Supervisor add-on)

Local-first CAP Edge agent for **Home Assistant OS**. Same agent as the Raspberry Pi install. No `configuration.yaml`.

## Install (HAOS)

### Recommended: public GitHub add-ons repo

Supervisor tracks Edge updates from a **public** add-ons-only repository
([`kc5uvc/cap-ha-addons`](https://github.com/kc5uvc/cap-ha-addons)).

1. From the private CAP repo (after Edge bumps):

```bash
python scripts/sync_ha_addon_edge.py
python scripts/publish_ha_addons_branch.py --push-public
```

2. In HA: **Settings → Add-ons → Add-on store → ⋮ → Repositories** → add:

```text
https://github.com/kc5uvc/cap-ha-addons
```

Then install **CAP Edge** from the store.

3. Later updates: refresh the store (**Check for updates**) → **Update** on CAP Edge.
   Remove any leftover **local** `/addons/cap_edge` folder so it does not keep you
   on an old version.

### Fallback: Synology git branch (`ha-addons`)

Supervisor can also track:

```text
http://<synology-host>/git/access-control#ha-addons
```

Publish with `python scripts/publish_ha_addons_branch.py` then
`git push origin ha-addons --force` (and Synology if dual-pushing).

### Lab copy (optional)

1. On a machine that can reach the HA host, copy or mount:

```text
integrations/homeassistant/addons/   →  /addons/   (Samba "addons" share)
```

Or add a git repository that contains [`repository.yaml`](../repository.yaml) under **Settings → Add-ons → Add-on store → ⋮ → Repositories**.

2. Before first build (and after Edge code changes), from the CAP repo root:

```bash
python scripts/sync_ha_addon_edge.py
```

Commit the updated `cap_edge/rootfs/` (or sync on the HA box before Install).

3. **Settings → Add-ons → Add-on store → CAP Edge → Install → Start**.
4. Open **Ingress** (or Open Web UI) → pairing page shows the **claim code**.
5. **Super Admin:** CAP Admin → select customer → System → Edge nodes → **Bind** to the **House** site (deployment tier Edge or Command). Customer logins do not see System or the header customer switcher.
6. After bind, Ingress reveals **edge_token**. CAP Edge **0.7.132+** also installs **CAP Access** into `custom_components` automatically — **Restart Home Assistant**, then HA **Devices & Services → Add Integration → CAP Access**:
   - Edge URL: `http://cap-edge:8080` (HAOS) or `http://<ha-lan-ip>:8080`
   - Paste token → continue → paste HA **long-lived access token** (existing Config Flow).
7. Map House doors in CAP Configure Door (locks / covers / contacts).
8. **Companion unlock + schedules (required):** For each person who unlocks from the HA app, CAP Admin → Users → set **Home Assistant user ID** (HA People UUID). In HA, use **`lock.cap_*`** on dashboards / Companion — not the native Z-Wave lock (CAP hides it when mapped). Companion unlock then runs the **same CAP schedules and groups** as badge/PIN (Edge **0.7.74+**, `cap_access` **0.5.0+**). Example: user denied a door after 9 PM → Companion unlock at 9:01 PM is denied. See [`README.md`](../../README.md) § Companion app unlock and CAP schedules.

Command UI: `http://<ha-host>:8080/command/`.

## End-user manuals

- **Complete Home Assistant setup** (Edge install, hide native locks / `lock.cap_*`, link HA users, notification Wizard):  
  → **[CAP Home + Home Assistant setup guide](HA_SETUP.md)**  
  Also in the main CAP repo: [`docs/ha_setup_manual.md`](../../../../docs/ha_setup_manual.md)

- **Z-Wave keypad locks** (PIN sync, S0 vs S2, RF, troubleshooting):  
  → **[Z-Wave locks with CAP Edge](ZWAVE.md)**  
  Also in the main CAP repo: [`docs/zwave_locks.md`](../../../../docs/zwave_locks.md)

## Options (Supervisor UI)

| Option | Default | Meaning |
|--------|---------|---------|
| `api_base` | `https://api.cloudaccesspro.net` | CAP Cloud API |
| `insecure` | off | Skip TLS verify to CAP (lab only) |
| `reported_host` | *(blank)* | Optional LAN IP/hostname browsers use for Command (e.g. `192.168.1.50`). Leave blank to auto-detect via Supervisor. |

Supervisor owns add-on updates. Edge **OTA is disabled** inside this container (`CAP_EDGE_NO_AUTO_UPDATE=1`).

**Open Edge Command** from CAP Cloud uses the phone-home LAN URL. Add-on **0.7.84+** reports the **HAOS host** IP (not the internal `172.30.x` Docker address). Requires `hassio_api: true`. Port **8080** must stay published on the host. If CAP still prompts for an IP once, enter the HA LAN address — it is saved; or set **`reported_host`** in add-on options.

Command camera tiles: update to **0.7.88+** (contain / enlarge / no empty black bars). Stale “Command not licensed” with Command set in Admin: **0.7.87+**.

## Shop Pi vs House HAOS

| | Shop | House |
|--|------|-------|
| Edge | Pi `cap-edge.service` | This add-on |
| CAP site | Shop | House |
| Physical doors | Only Shop doors | Only House doors |

Do not bind the same Edge to two sites. Do not map the same physical lock on both sites. One shared Home Assistant may still expose entities for both Edges.

## Persistence

`/data` holds `state.json`, replica DB, pepper, `ha.json`, and a stable `hardware_id`. Rebuilding the add-on keeps the claim/bind as long as `/data` is intact.

## Versioning

`config.yaml` `version` tracks [`edge/VERSION`](../../../../edge/VERSION). Run `sync_ha_addon_edge.py` when bumping.
