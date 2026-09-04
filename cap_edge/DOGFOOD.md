# CAP Edge HAOS — House dogfood checklist

Use after installing the Supervisor add-on from `integrations/homeassistant/addons/`.

1. [ ] Sync + install: `python scripts/sync_ha_addon_edge.py`, copy addons to HA `/addons` (or add repo), Install/Start **CAP Edge** **0.7.132+** (ships CAP Access into `custom_components`).
2. [ ] Ingress opens `/support/pair` with a **claim code** (also printed in add-on logs). Confirm Ingress shows CAP Access installed / restart needed.
3. [ ] CAP Admin → bind claim to **House** site (not Shop). Shop Pi Edge stays bound to Shop.
4. [ ] **Restart Home Assistant**, then Ingress shows **edge_token** → Add Integration **CAP Access** → URL `http://cap-edge:8080` + token → HA LLAT → bridge ready.
5. [ ] Configure Door: map House Z-Wave `lock.*` (+ optional contact) → Command Unlock/Lock / open-closed.
6. [ ] **PIN sync:** re-enter any PIN that shows “(not syncable)” in Admin; Command door → **Sync PINs to lock**; then **Audit lock slots** (expect Audit 100%); on drift use **Reprogram lock PINs**. Confirm slots 2+ on the lock (KeyMaster must not own CAP slots).
7. [ ] Confirm Shop Pi still phones home / Shop doors unchanged (separate `hardware_id` + site).
8. [ ] **Companion ACL:** link each HA person → CAP user (**Home Assistant user ID** in Admin). Confirm Companion unlock uses **`lock.cap_*`** only. Test outside schedule window → unlock denied (same as badge/PIN).

Pairing API: `GET /api/support/pair` (full token only via Ingress `X-Hass-Source` or Bearer).
