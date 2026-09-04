# CAP Home + Home Assistant — complete setup guide

**Who this is for:** homeowners and site operators who want CAP access control to work with Home Assistant (HAOS or a Pi Edge), phone unlocks, and door alerts.

**Reading level:** plain English. Follow the chapters in order the first time. Later, jump to the chapter you need.

**What you will finish with:**

1. CAP Edge running next to Home Assistant  
2. Doors mapped in CAP Admin  
3. CAP lock entities (`lock.cap_*`) on dashboards and in Companion  
4. Each person linked so phone unlocks obey CAP schedules  
5. Optional door alerts built with the Home Assistant Wizard  

**Related guides:**

- Z-Wave PIN sync, S0/S2, and radio tips → [`ZWAVE.md`](ZWAVE.md)  
- Short installer notes → [CAP Edge add-on docs](DOCS.md)

---

## Chapter 1 — How the pieces fit together

Think of four layers:

| Layer | What it does |
|--------|----------------|
| **CAP Admin (cloud)** | Who may enter, when, and which door. Link Home Assistant users. Super Admins also bind Edge nodes. |
| **CAP Edge** | Small agent on your home network (HAOS add-on or Raspberry Pi). Applies rules locally. Syncs keypad PINs. Talks to Home Assistant. |
| **Home Assistant** | Z-Wave / Zigbee radios, Companion app, dashboards, notifications. Hosts the **CAP Access** integration. |
| **The door** | Keypad codes on the lock, and/or phone unlock through a CAP lock entity. |

![How CAP, Edge, Home Assistant, and the door fit together](images/ha_setup/01_system_overview.png)

### Who signs in to CAP Admin (important)

| Role | What you see in CAP Admin |
|------|---------------------------|
| **Customer account** (site owner / household admin — not Super Admin) | Only **your** customer. No customer dropdown in the header. No **System** or **Admin** tabs. Users, Doors, Groups, Schedules, and the rest apply only to your account. |
| **Super Admin** (CAP staff / factory / multi-tenant support) | Header **Customer…** switcher, **+ Add**, **View as…**, plus **System** and **Admin**. You must pick a customer before working on that account. |

![Customer login: no customer switcher in the header](images/ha_setup/10_tenant_header_no_customer_combo.png)

If you are a normal customer login, skip every “select the customer in the header” step in this guide — you are already on your account.

### What lives where (so you are not hunting)

| Job | Where you do it |
|-----|------------------|
| Create users, groups, schedules | CAP Admin (your account) |
| Map a lock / garage / door sensor | CAP Admin → Doors → **Configure** |
| Link a person to their Home Assistant account | CAP Admin → Users → **Home Assistant user:** |
| Bind a new Edge / Pi to a site | **Super Admin** → **System → Edge nodes** (customers do not see System) |
| Day-to-day phone unlock | Home Assistant Companion on **`lock.cap_*`** |
| Push / check keypad PINs on Z-Wave | Edge Command on your site Wi‑Fi |
| Build phone alerts | Home Assistant Wizard on Edge (`/support/ha-automations`) |

---

## Chapter 2 — Before you start (checklist)

You need:

- [ ] A working **Home Assistant** (HAOS is the usual house path)  
- [ ] A CAP customer and a **House** (or home) site set to deployment **CAP Edge** or **CAP Command**  
- [ ] At least one door you will map (Z-Wave lock, Zigbee lock, or HA garage cover)  
- [ ] Ability to install Supervisor add-ons (or a Pi for Edge)  
- [ ] Soft versions that match this guide: Edge **0.7.132+** (auto-installs CAP Access on HAOS), CAP Access integration **0.5.1+** (hides native locks safely), Edge **0.7.74+** Companion ACL / **0.7.76+** HA user dropdown

Optional but recommended:

- [ ] Home Assistant Companion on each phone that should unlock  
- [ ] Z-Wave JS already pairing your locks (see the Z-Wave guide for radio health)

---

## Chapter 3 — Install CAP Edge on Home Assistant OS

### 3.1 Add the CAP add-ons store

1. In Home Assistant go to **Settings → Add-ons → Add-on store**.  
2. Open the three-dot menu → **Repositories**.  
3. Add:

```text
https://github.com/kc5uvc/cap-ha-addons
```

4. Find **CAP Edge** → **Install** → **Start**.

### 3.2 Open pairing (Ingress)

1. Open the add-on → **Open Web UI** / **Ingress**.  
2. You should see **CAP Edge pairing** with a **Claim code**.  
3. Keep that page open.

### 3.3 Bind the Edge in CAP Admin (Super Admin)

Binding an Edge node is a **Super Admin** job. Customer logins do **not** get the **System** tab or the header customer switcher — they only work inside the customer account they belong to.

![CAP Admin System tab — Edge nodes bind area](images/ha_setup/09_admin_edge_bind.png)

**If you are Super Admin (installer / CAP staff):**

1. Sign in to CAP Admin.  
2. Select the **customer** in the header (**Customer…**).  
3. Go to **System**.  
4. Under **Edge nodes**, enter the **Claim code**, pick the **House** site, give it a name (for example `House Edge`), then **Bind**.  
5. Return to the add-on **Ingress** page. After bind you should see the **Edge API token**. Copy it (or leave Ingress open for the homeowner).

**If you are the homeowner / customer admin:**

1. Install and start the add-on; open **Ingress** and leave the claim code visible for your installer, **or**  
2. After Super Admin has bound the Edge, open **Ingress** again and copy the **Edge API token** yourself for the CAP Access integration step.

> Tip: Do not bind the House Edge to a Shop site (or the other way around). One Edge, one site.

### 3.4 Add-on options (usually leave alone)

| Option | Typical value |
|--------|----------------|
| `api_base` | `https://api.cloudaccesspro.net` |
| `insecure` | off |
| `reported_host` | blank, or your HA LAN IP if Command needs a nudge |

Edge OTA inside the add-on is off on purpose. Updates come from Supervisor **Check for updates**.

---

## Chapter 4 — Install the CAP Access integration

CAP Access is the Home Assistant bridge that shows CAP doors (`lock.cap_*`, sensors, switches).

### 4.1 On Home Assistant OS (recommended — UI only)

CAP Edge **ships CAP Access** and installs it into Home Assistant for you.

1. Install / update / start the **CAP Edge** add-on (Chapter 3).  
   On first start (and when the integration version changes), Edge copies  
   `custom_components/cap_access` into your Home Assistant config.  
2. Open the add-on **Ingress** pairing page — it shows whether CAP Access was installed and if a restart is needed.  
3. In Home Assistant: **Settings → System → Restart** (required once after a new/updated install).  
4. **Settings → Devices & Services → Add Integration → CAP Access**

You do **not** need Samba, SSH, or a manual `cp` on HAOS.

> When Supervisor asks to approve access to the Home Assistant configuration folder, allow it — that is how Edge places the integration.

### 4.2 Pi / Docker Edge (manual, first time only)

If Edge runs on a Raspberry Pi or Docker (not the HAOS add-on), copy the integration once:

```bash
mkdir -p /config/custom_components
# copy integrations/homeassistant/custom_components/cap_access from the CAP repo
```

Restart Home Assistant.

### 4.3 Configure CAP Access

1. **Settings → Devices & Services → Add Integration → CAP Access**  
2. **Edge base URL** (HAOS): `http://cap-edge:8080`  
3. **Edge API token**: paste from Ingress (or CAP Admin → site Edge ⋯ → **Show CAP Access key**)  
4. Continue to **Door alerts into Home Assistant**:  
   - Turn on CAP → HA events  
   - HA URL as Edge sees it: `http://homeassistant:8123` on HAOS  
   - Paste a Home Assistant **long-lived access token** (Profile → Security → Long-Lived Access Tokens)

When this works, Edge can fire `cap_access` events into Home Assistant for Logbook and alerts.

---

## Chapter 5 — Map doors in CAP Admin

![Doors tab in CAP Admin](images/ha_setup/08b_doors_tab.png)

1. Sign in to CAP Admin (customer logins are already on their own account; Super Admins select the customer in the header first).  
2. Open **Doors**.  
3. Create or pick a door → **Configure**.

![Configure Door — Z-Wave example with HA lock entity](images/ha_setup/08_admin_configure_door.png)

### 5.1 Choose the right type

| Type in CAP | Use when |
|-------------|----------|
| **Z-Wave (HA)** | Keypad lock on Z-Wave JS |
| **Zigbee (HA)** | Zigbee lock entity in HA |
| **Cover (HA bay / garage)** | Garage / bay `cover.*` |
| **ESP32 Door Controller** | CAP Hub / ESP strike (not this HA chapter) |

### 5.2 Pick the Home Assistant entity

- **HA lock entity** — the native lock, for example `lock.front_door`  
- **Door sensor (open/closed)** — optional `binary_sensor.*`  
- **HA cover entity** — for garage/bay covers  

Dropdowns fill from Edge phone-home (locks need Edge **0.7.57+**, contacts **0.7.58+**, covers **0.7.55+**). If the list is empty, choose **Other…** and type the entity id, then reopen Configure Door after Edge is healthy.

### 5.3 Save

Click **Save**. Edge and the CAP Access integration will learn the mapping on the next refresh.

---

## Chapter 6 — Hidden native locks and `lock.cap_*` (read this twice)

This is the heart of CAP Home on Home Assistant.

### What CAP does

When a door is mapped to a native `lock.*`:

1. The integration creates a new lock entity: **`lock.cap_<door_id>`**  
   - Friendly name looks like **CAP · Front door**  
2. The **native** Z-Wave/Zigbee lock is **hidden** from normal UI lists  
3. The native lock is **not disabled** — Edge still reads it for online / locked state  

![Native lock hidden vs CAP lock to use](images/ha_setup/02_hidden_vs_cap_locks.png)

### Why hide?

If phones unlock the raw Z-Wave lock, they can skip CAP schedules and groups. Hiding nudges everyone onto the CAP lock, where Edge checks rights first.

### What you must put on dashboards and Companion

| Use | Do not use |
|-----|------------|
| `lock.cap_front_door` (example) | `lock.front_door` (hidden native) |
| CAP · Front door | The Z-Wave device lock tile |

### Other entities per door

On the CAP door device you will also see sensors and switches such as:

- **Door** (contact open/closed)  
- **Online**  
- **Unlocked**  
- **Held unlocked**  
- **Deny all**  

### Garage covers

Mapped covers open through CAP when you use the CAP door path. If Companion still exposes the raw `cover.*`, that cover can bypass schedules — prefer the CAP door entity or restrict the cover in HA.

### If you remove CAP Access

Uninstalling / disabling the integration restores native locks (clears CAP’s hide flags).

---

## Chapter 7 — Add people in CAP and link Home Assistant users

Phone unlock only works when CAP knows which CAP user matches the person signed into Companion.

![Users tab](images/ha_setup/07b_users_tab.png)

### 7.1 Create the CAP user

1. **Users → + Add New User**  
2. Name, PIN / badge as needed  
3. Put them in the right **group** and **schedule**  
4. Make sure the group includes the doors they should open  

### 7.2 Link Home Assistant user

![Home Assistant user field on the CAP user form](images/ha_setup/07_admin_ha_user_link_focus.png)

1. On the same user form, find **Home Assistant user:**  
2. Pick the matching person from the list (or leave **— Not linked —** for keypad-only people)  
3. **Save**

![Example of who should be linked](images/ha_setup/03_link_users_table.png)

### Where the list comes from

Edge reads Home Assistant people (needs the long-lived token and Edge **0.7.76+**), phones them home, and CAP Admin fills the dropdown. If the list is empty:

- Confirm CAP Access setup pasted the HA token  
- Confirm Edge is online and has phoned home  
- Confirm the HA long-lived token belongs to an admin-capable user  

You can also look up the UUID under Home Assistant **Settings → People**.

### 7.3 Test schedule respect

Example: Joe’s group loses Back door after 9:00 PM.

1. Joe’s CAP user is linked to Joe’s HA person  
2. Companion favorites **`lock.cap_back_door`**  
3. At 9:01 PM Joe taps unlock → **denied**, door stays locked  
4. Logbook / `cap_access` shows the denial  

Unlinked HA users are always denied for Companion unlock (fail closed).

---

## Chapter 8 — Set up Companion and dashboards

1. Install **Home Assistant Companion** for each person.  
2. Sign in as **that person’s** Home Assistant user (the one linked in CAP).  
3. Add favorites / dashboard tiles for **`lock.cap_*` only**.  
4. Remove favorites for hidden native locks if any still appear under “unused entities.”  

### Common mistakes

| Mistake | What happens |
|---------|----------------|
| Unlocking native `lock.*` | May skip CAP schedules |
| Wrong HA account in Companion | ACL runs for whoever is logged in |
| CAP user not linked | Unlock denied |
| Using raw `cover.*` for garage | May skip CAP schedules |

Operator unlock from **Edge Command** is separate — it is for on-site ops, not end-user schedule ACL.

---

## Chapter 9 — Home Assistant Wizard (notification YAML builder)

Edge can push door events into Home Assistant. The Wizard helps you build a notify automation without hand-writing YAML.

**Open on the Edge LAN:**

```text
http://<ha-host-or-edge>:8080/support/ha-automations
```

![Home Assistant Wizard — connect and what to notify on](images/ha_setup/04_ha_wizard_top.png)

### 9.1 Sections you will use

1. **Connect** — only needed if you open the Wizard from outside the Edge LAN (Edge URL + token). On LAN, skip it.  
2. **What to notify on** — automation name, doors, events:  
   - Granted  
   - Denied  
   - Remote open  
   - Door forced  
   - Door stuck  
3. **When** — any time, weekdays, weekends, or custom days + time window  
4. **Deliver to** — `notify.mobile_app_*` services  
5. **Message format** — title/body templates (`{user}`, `{door}`, `{time}`, …)  
6. **Delivery** — iPhone interruption, Android options, optional camera snapshot  
7. **Create / update** — **Update YAML**, **Copy YAML**, or **Install / update in Home Assistant**

![Wizard install actions and YAML preview](images/ha_setup/06_ha_wizard_install.png)

### 9.2 Install into Home Assistant

Prefer **Install / update in Home Assistant** while on the LAN. That creates or updates a UI automation with an id like `cap_notify_*`.

You can also **Copy YAML** and paste it into your own automations if you like editing by hand.

### 9.3 What fires the alert

Edge emits Home Assistant events of type **`cap_access`** (and related status events). Fields include door name, user name, outcome (`granted` / `denied`), kind, reason, and message.

Needs Edge with HA bridge configured (the long-lived token from Chapter 4).

---

## Chapter 10 — Z-Wave keypad PINs (short pointer)

If the lock has a keypad, CAP can keep slots **2–30** matched to people who are allowed right now.

- Day-to-day: Edge syncs in the background  
- On the LAN: Edge Command → door → **Check** / **Push** / **Force rewrite**  
- Full explanation (S0 vs S2, radio, troubleshooting): [`ZWAVE.md`](ZWAVE.md)

Do not run KeyMaster (or another usercode manager) on the same slots CAP owns.

---

## Chapter 11 — End-to-end first-run path (do this once)

1. Install and start **CAP Edge** add-on → copy **Claim code**.  
2. **Super Admin:** CAP Admin → select customer → **System → Edge nodes → Bind** to House. (Customer logins do not see System.)  
3. Copy **Edge API token** from Ingress (homeowner or installer).  
4. **HAOS:** Edge already installed CAP Access — **Restart Home Assistant**, then Add Integration **CAP Access** → Edge URL + token → HA long-lived token.  
   (**Pi/Docker Edge:** copy `custom_components/cap_access` first, then restart.)  
5. **Configure Door** → type Z-Wave/Cover/Zigbee → pick HA entity → Save.  
6. In HA, confirm devices show **CAP · …** locks (`lock.cap_*`).  
7. Confirm native mapped locks are hidden.  
8. Create CAP users → set **Home Assistant user:** → groups/schedules.  
9. Companion favorites = CAP locks only → test unlock in-window and after-hours.  
10. Optional: open Wizard → install door alerts.  
11. Optional: Check Z-Wave PIN sync on Edge Command.

---

## Chapter 12 — Troubleshooting

### Companion unlock denied for everyone

- CAP Access installed and talking to Edge?  
- Each person linked under **Home Assistant user:**?  
- Unlocking `lock.cap_*` (not a leftover native lock)?  
- Signed into Companion as the linked HA person?

### Native lock still visible

- Door mapping saved with a real `lock.*` entity?  
- CAP Access **0.5.1+**? Restart Home Assistant after upgrading the integration.  
- Check Entity Registry → native lock → Hidden by integration.

### Configure Door lock list empty

- Edge online and phoned home?  
- HA token on Edge?  
- Version new enough to upload locks? Use **Other…** meantime.  
- Empty list + cloud API hiccup ≠ deleted entities — reopen the modal later.

### No HA users in the dropdown

- Edge **0.7.76+**, HA bridge token present, Edge phoned home after token save.  

### Alerts never arrive

- Wizard / automation enabled in HA?  
- `notify.mobile_app_*` correct for that phone?  
- Events enabled in CAP Access config?  
- Test with a known grant/deny at the door.

### Edge Command will not open from cloud

Edge Command is for **site Wi‑Fi or VPN**, not the public internet. Use the LAN URL `http://<ha-host>:8080/command/`.

---

## Chapter 13 — Safety notes

- **REX** (request to exit) on CAP Hub / ESP doors always releases when wired — that path is separate from Home Assistant unlock.  
- Z-Wave remote unlock still needs radio + Home Assistant. Plan emergency exit the way your local code and hardware require.  
- Never put long-lived tokens or Edge tokens into git or shared screenshots.

---

## Chapter 14 — Short FAQ

**Does CAP replace Home Assistant?**  
No. CAP decides who/when. Home Assistant owns radios, phones, and automations.

**Does CAP replace KeyMaster?**  
No. CAP is access control plus sync. Do not let both fight over the same keypad slots.

**Will keypad codes work if the internet is down?**  
Codes already on the lock usually will. Changing who is allowed needs Edge + Home Assistant on the LAN.

**Can I mix Z-Wave doors and CAP Hub / ESP32 doors?**  
Yes. Use each where it fits.

**Which lock entity do I put on the phone?**  
Always **`lock.cap_*`**.

---

## Screenshot index

| Figure | File |
|--------|------|
| System overview | `images/ha_setup/01_system_overview.png` |
| Hidden vs CAP locks | `images/ha_setup/02_hidden_vs_cap_locks.png` |
| Link users example | `images/ha_setup/03_link_users_table.png` |
| Notification Wizard top | `images/ha_setup/04_ha_wizard_top.png` |
| Wizard install / YAML | `images/ha_setup/06_ha_wizard_install.png` |
| Admin home | `images/ha_setup/07_admin_home.png` |
| Users tab | `images/ha_setup/07b_users_tab.png` |
| Home Assistant user field | `images/ha_setup/07_admin_ha_user_link_focus.png` |
| Configure Door | `images/ha_setup/08_admin_configure_door.png` |
| Edge bind (System, Super Admin) | `images/ha_setup/09_admin_edge_bind.png` |
| Customer header (no switcher) | `images/ha_setup/10_tenant_header_no_customer_combo.png` |
