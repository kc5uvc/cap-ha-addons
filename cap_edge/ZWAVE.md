# Z-Wave locks with CAP Edge

**Who this is for:** homeowners and site operators using CAP Edge with Home Assistant and Z-Wave keypad locks.

**What you will learn:** how CAP puts PINs on your locks, why the radio link matters, what S0 and S2 mean, and what to do when sync looks wrong.

---

## The big picture

CAP decides **who** may open a door and **when**. Your Z-Wave lock is the **keypad on the door**.

Home Assistant (with Z-Wave JS) owns the **radio** that talks to the lock. CAP Edge sits next to Home Assistant and asks it to add or remove PIN codes so the lock matches CAP’s rules.

```text
  CAP Cloud / Admin          CAP Edge                 Home Assistant              Lock
  (users, schedules)  →  (decides PINs)  →  (Z-Wave JS radio)  →  (keypad slots)
```

Once a PIN is on the lock, someone can unlock at the keypad **even if the internet is down**. That is one of the strengths of Z-Wave locks.

CAP does **not** replace Z-Wave JS. It works **with** it.

---

## What CAP syncs (and what it does not)

### PIN codes on the keypad

For each person who should use a Z-Wave keypad:

1. They need a PIN in CAP.
2. They need access to that door (group, schedule, or rights).
3. CAP Edge assigns them a **slot number** (like a mailbox number on the lock).

Rules that matter day to day:

| Topic | What CAP does |
|--------|----------------|
| Slot numbers | Uses slots **2 through 30** (about **28 people** per site) |
| Same person, many locks | Same slot number on every Z-Wave lock at that site |
| Slot 1 | Left alone — often the lock’s **programming / master** code |
| Schedules | When access is allowed, CAP **puts** the PIN on that door’s lock. When access ends, CAP **clears** that slot on that door |
| Secrets | CAP does not show full PINs in Check results. It compares private fingerprints |

Badges, phone Bluetooth, and CAP Hub readers are a different path. Most Z-Wave consumer locks only store **PIN codes**.

### Remote unlock from the app

Companion / Home Assistant unlock uses CAP’s **`lock.cap_*`** entities (not the hidden native Z-Wave lock). That path still needs a live radio link to the lock **at unlock time**.

Keypad PINs already on the lock keep working locally after a successful sync.

---

## How the sync process works

Think of each keypad slot as a small locker on the lock. CAP Edge tries to keep those lockers matching CAP’s allow list.

### Automatic updates

After CAP Edge phones home and refreshes its local copy of users and rights, it reviews Z-Wave doors and:

- **Sets** PINs for people who are allowed right now  
- **Clears** PINs for people who are not allowed on that door right now  

This usually happens in the background every couple of minutes.

### Tools in Edge Command (on your site network)

Open **Edge Command**, pick the door, then:

| Button | What it does |
|--------|----------------|
| **Check** | Reads the lock’s slots and compares them to CAP (no PINs displayed) |
| **Push** | Writes only slots that look stale or unfinished |
| **Force rewrite** | Retries slots that failed or are still settling (does not wipe healthy slots) |

Busy messages may say the lock is **settling**. That means Home Assistant accepted the write, but the lock is still catching up. Wait about a minute and **Check** again.

### If the lock is “Dead” or unavailable

Z-Wave nodes sometimes show **Dead** or **unavailable** when the radio path is weak. CAP Edge will:

1. **Refuse** to hammer the lock with more writes while it is dead  
2. **Queue** the needed PIN changes  
3. **Retry** when the lock comes back **Alive**

You may also see Live Log alerts when a mapped lock goes offline or comes back online.

### Slot 1 (programming code)

CAP never uses slot 1 for normal user PINs. If someone’s everyday PIN accidentally sits in slot 1, that person’s normal site slot can look “blocked.” Clear slot 1 with the lock’s **programming code** on the keypad (or set that user row to **Available** in Z-Wave JS UI), then Push or Force rewrite again.

---

## S0 vs S2 (security modes)

Z-Wave locks encrypt traffic to the controller. Two common modes:

### S0 (Security 0)

- Older style used by many Yale / Schlage modules still in homes  
- Safe encryption, but **chatty**: each command needs extra back-and-forth messages  
- On a weak radio path, those extra messages pile up and the lock can look Dead for a while  

Many Assure-style modules (often the green **ZW2** card) only support **S0**.

### S2 (Security 2)

- Newer style (often a black **ZW3** / Z-Wave Plus v2 module on supported locks)  
- Less chatter for the same work  
- Easier on the mesh when you add or remove many PINs  

**Important:** CAP works with both. Switching to S2 (when your lock’s radio module supports it) can make sync smoother, but it does **not** fix a bad radio path by itself. If the lock can barely hear the network, S2 will still struggle.

How to check: in Z-Wave JS UI, open the lock node and look at its security / inclusion class, or read the part number on the radio module inside the lock.

---

## Why good RF connectivity matters

Z-Wave is a short-range radio mesh. Messages hop through nearby powered devices to reach battery locks.

A lock can be only **10–15 feet** from a strong node and still have a **poor** link if the path is noisy or blocked. Distance alone does not guarantee a good connection.

### Signs of a weak link

- Lock flips between **Alive** and **Dead** in Z-Wave JS or Home Assistant  
- Topology map shows a **red** line to that lock  
- Check / Force rewrite reports empty slots that appear later in Z-Wave JS UI  
- PIN sync works on one lock (for example a garage) but not on doors with weaker links  

### What helps

1. Keep powered Z-Wave devices (repeaters, switches, plugs) with a clear path toward the lock  
2. Avoid placing the only repeater right next to a loud Wi‑Fi access point if you can help it  
3. Wake the lock (keypad activity) before a big sync if it has been quiet  
4. Heal or rebuild **routes for that lock** when it is Alive — not while it is Dead  
5. Remove long-dead unused nodes so they do not confuse routing  

CAP and tools like KeyMaster cannot create a strong radio path. They can only wait, retry, and report honestly when the link is weak. Fixing RF is a **site / mesh** job.

---

## Day-to-day setup checklist

1. Door type **Z-Wave** in CAP, with the correct Home Assistant **`lock.*`** entity mapped  
2. Use **`lock.cap_*`** on dashboards and Companion (CAP hides the native lock so schedules are not bypassed)  
3. Each Companion user has a **Home Assistant user ID** linked in CAP Admin  
4. PINs that should sync were entered (or re-entered) so Edge can sync them  
5. Edge add-on / agent is current enough for site-owned slots (see Edge version notes in the add-on docs)  
6. Do not run another usercode manager (for example KeyMaster) on the **same** slots CAP owns  

---

## Troubleshooting tips

### Check shows less than 100%, but the code is on the lock

Yale and similar locks can take **30–60+ seconds** to finish after a write. CAP may show **pending settle** or “missing on readback.” Wait, then **Check** again. Prefer Push / Force rewrite only for slots that are still wrong.

### One user never matches

- Confirm they have door access **right now** (schedule / group)  
- Confirm they have a site slot (Check may say “no site slot” until cloud + phone-home catch up)  
- Look for **blocked by slot 1** → clear slot 1 with the programming code  
- If the lock was Dead during sync, wait until Alive; Edge should retry  

### Force rewrite seems slow

Under S0 and weak RF, each slot can take a long time. Force rewrite only retries **stale / pending** slots. Keep the Command page open until the result dialog appears.

### Lock is Dead often

1. In Z-Wave JS UI, open **Statistics** for that node (failed sends, timeouts)  
2. Ping the node when Alive  
3. Improve mesh toward that door (repeater placement)  
4. Pause heavy PIN rewrites until the link is stable  

Keypad unlock with codes **already stored** may still work while the controller cannot reach the lock. Remote unlock and new PIN sync will not.

### Internet is down

- Keypad PINs already on the lock: usually still work  
- Changing who is allowed in CAP: needs Edge + Home Assistant when you want the lock updated  
- Cloud cannot drive Z-Wave RF by itself if Home Assistant / the controller is down  

### Deny all on a Z-Wave door

Deny all blocks normal unlock paths. On Z-Wave doors, CAP also clears its managed keypad slots (slot 1 left alone) and restores them when Deny all is turned off.

---

## Safety notes (doors)

- **REX (request to exit)** on CAP Hub / ESP doors always releases the door when wired — that is separate from Z-Wave PIN sync.  
- Z-Wave remote unlock still depends on radio and Home Assistant. Plan emergency exit the way your local code and hardware require.  

---

## Short FAQ

**Does CAP replace KeyMaster?**  
No. CAP is access control (who / when) plus sync. KeyMaster is a Home Assistant package for managing lock codes. Do not let both fight over the same slots.

**Will my codes work if CAP Cloud is offline?**  
Codes already written to the lock usually will. Updating codes needs Edge and Home Assistant on the LAN.

**How many keypad users can I have?**  
CAP Home standardizes on slots **2–30** (about 28 users) per site for reliable sync and support.

**Can I mix Z-Wave and CAP Hub / ESP32 doors?**  
Yes. Use each where it fits. Z-Wave is excellent for local keypad + Home Assistant. Hub / ESP32 is the path when you want full cloud failover on that opening.

---

## Where to click

| Task | Where |
|------|--------|
| Map the HA lock to a CAP door | CAP Admin → Configure Door |
| Check / Push / Force rewrite PINs | Edge Command → door → PIN tools |
| Watch Dead / Alive lock alerts | CAP Live Logs (when Edge reports them) |
| Inspect radio health | Home Assistant → Z-Wave JS UI → node → Statistics / topology |

For the full Home Assistant setup (Edge, `lock.cap_*`, user linking, notification Wizard), see [HA_SETUP.md](HA_SETUP.md).

For the full Home Assistant setup (Edge, `lock.cap_*`, user linking, notification Wizard), see [HA_SETUP.md](HA_SETUP.md).

For install and pairing of the CAP Edge add-on itself, see the main [CAP Edge add-on docs](DOCS.md).
