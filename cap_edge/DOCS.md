# CAP Edge (Supervisor add-on)

Local-first CAP Edge agent for **Home Assistant OS**. Same agent as the Raspberry Pi install. No `configuration.yaml`.

## Install (HAOS)

### Lab / dogfood (this repo)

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
5. In CAP Admin → System → Edge nodes → **Bind** to the **House** site (deployment tier Edge or Command).
6. After bind, Ingress reveals **edge_token** → HA **Devices & Services → Add Integration → CAP Access**:
   - Edge URL: `http://cap-edge:8080` (HAOS) or `http://<ha-lan-ip>:8080`
   - Paste token → continue → paste HA **long-lived access token** (existing Config Flow).
7. Map House doors in CAP Configure Door (locks / covers / contacts).

Command UI: `http://<ha-host>:8080/command/`.

## Options (Supervisor UI)

| Option | Default | Meaning |
|--------|---------|---------|
| `api_base` | `https://api.cloudaccesspro.net` | CAP Cloud API |
| `insecure` | off | Skip TLS verify to CAP (lab only) |

Supervisor owns add-on updates. Edge **OTA is disabled** inside this container (`CAP_EDGE_NO_AUTO_UPDATE=1`).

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
