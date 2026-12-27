<div align="center">

# 🔔 RecruitSage Alert Bot

**Placement deadlines that find you, not the other way round.**

A self-hosted Discord bot that watches the Thapar placement portal for postings open to your batch,<br/>
reminds you before they close, and stops the moment you say you're done.

![Python](https://img.shields.io/badge/python-3.12-blue?style=flat-square&logo=python&logoColor=white)
![Discord](https://img.shields.io/badge/discord.py-bot-5865F2?style=flat-square&logo=discord&logoColor=white)
![Docker](https://img.shields.io/badge/docker-ready-2496ED?style=flat-square&logo=docker&logoColor=white)
![Portal access](https://img.shields.io/badge/portal%20access-read%20only-brightgreen?style=flat-square)

</div>

> [!IMPORTANT]
> Unofficial student project. Not affiliated with or endorsed by Thapar Institute or RecruitSage.
> It uses your own session, against your own account. Check your institute's rules before running it.

<details>
<summary><kbd>Table of contents</kbd></summary>

- [✨ Features](#-features)
- [🚀 Quick start](#-quick-start)
- [🛳 Deploying](#-deploying)
- [💬 Commands](#-commands)
- [⚙️ Configuration](#️-configuration)
- [🧠 How it works](#-how-it-works)
- [🔒 Security and privacy](#-security-and-privacy)
- [🧪 Development](#-development)

</details>

## ✨ Features

- **New posting alerts** for your batch, with buttons to open, apply on the company site and read the JD.
- **Deadline reminders** at 48h, 24h, 6h and 2h, never during quiet hours and never after the deadline.
- **Per-person tracking.** *I applied* or *Not for me* stops your reminders, not your friends'.
- **Search and stats** from Discord: pending, applied, every tracked posting, average CTC and stipend.
- **Change settings live** with `/config`, no restart.
- **Read only.** It never writes to the portal and never looks at application records.

### Alerts that respect your sleep

Reminders fire at 48h, 24h, 6h and 2h before a deadline, clamped into your
active hours (default 07:00–01:00 IST):

- A reminder landing in quiet hours moves **earlier**, never later. A 03:00
  deadline is nudged at 00:59, because 07:00 would be four hours too late.
- Reminders that collapse onto the same moment are merged into one ping.
- A new posting found at 04:00 is held until 07:00 — unless its deadline falls
  before then, in which case it goes out immediately.
- A reminder whose slot already passed is dropped, not fired late.

### Knowing when to stop

The buttons are the only signal, for everyone including you:

| Button | Effect |
| --- | --- |
| **I applied** | Stops all reminders for that posting, for you |
| **Not for me** | Same, for postings you are skipping |

This is deliberate: reminders keep coming until *you say so*, regardless of
what the portal thinks. Applying on the website does not silence the bot —
pressing the button does. That way the reminder stops when you have decided
you are done, not when a row appears in a database.

Buttons are per-person, so your reminders stopping does not stop your friends'.
Reminders `@`-mention only the people who have not settled a posting yet, and a
reminder with nobody left to mention is dropped rather than sent. Clicking the
same button again undoes it.

There is no way to detect a friend's application status without holding their
portal login, and row-level security means one account can never see another's
records — so buttons are the mechanism for everybody.

## 🚀 Quick start

### 1. Install

```bash
pip install -r requirements.txt
cp .env.example .env
```

### 2. Create the Discord bot

At <https://discord.com/developers/applications>: New Application → Bot →
Reset Token, and copy the token into `DISCORD_TOKEN`.

Under **Bot → Privileged Gateway Intents**, enable **Server Members Intent**.
The bot needs it to work out who has not applied yet. Without it, reminders
fall back to pinging the whole role.

Invite it with the `bot` and `applications.commands` scopes, and the
**Send Messages**, **Embed Links**, **Read Message History**, and
**Mention @everyone, @here and All Roles** permissions:

```
https://discord.com/api/oauth2/authorize?client_id=YOUR_APP_ID&permissions=216064&scope=bot%20applications.commands
```

That last permission is what lets the bot actually ping. Without it, alerts
still post but notify nobody, which looks identical to the bot being down. The
bot checks this at startup and logs a warning if it cannot ping.

### 3. Fill in the IDs

Turn on Developer Mode in Discord (Settings → Advanced), then right-click to
copy IDs for `DISCORD_GUILD_ID`, `ANNOUNCE_CHANNEL_ID`, `BATCH_ROLE_ID` (the
role to ping, e.g. `@2027`, or the word `everyone`) and `OWNER_DISCORD_ID`
(yourself).

Set `REMINDER_CHANNEL_ID` as well to keep deadline reminders in their own
channel, leaving the announce channel as a clean list of new postings. Leave it
blank to keep everything together. Reminders sent to a separate channel carry a
link back to the original announcement, since a reply cannot cross channels.

### 4. Link your portal session

First set `PORTAL_ANON_KEY` in `.env`. It is the public key the portal's own web app sends with
every request: sign in to the portal, open DevTools → Network, pick any request to
`api.recruit.thapar.edu`, and copy its `apikey` header.

Then capture your session:

```bash
python -m scripts.link_session
```

You sign in, and the bot reuses the session you created.

Password sign-in is not an option against recruit.thapar.edu: its login form
sits behind a Cloudflare Turnstile CAPTCHA, which refuses the request before any
credential is read. Only a person can clear that, which is the point of it. Token
refresh is unaffected, so the session captured below keeps working normally.
`scripts.check_auth` will say so plainly if you try.

Sign in via an **incognito window** first, and close it afterwards without
logging out. A normal tab keeps refreshing the same session in the background,
and since refresh tokens rotate on use, the browser and the bot invalidate each
other within hours.

Note that logging out on *any* device may revoke every session for your
account, including the bot's — the portal calls `signOut()` without a scope in
at least one place, which defaults to global.

### 5. Seed, so launch day is not a wall of messages

```bash
python -m scripts.seed
```

Records every posting currently open as already announced. Without it, the
first run announces all of them at once. Deadline reminders still apply to
seeded postings — this suppresses the burst, not the reminders.

### 6. Run

```bash
python -m bot
```

## 🛳 Deploying

Debian and Ubuntu refuse `pip install` into the system Python (PEP 668), so use
a virtual environment:

```bash
sudo apt install -y python3-venv        # if python3 -m venv fails
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
chmod 600 .env                          # it holds your portal token
```

Run the one-time setup with that interpreter:

```bash
.venv/bin/python -m scripts.link_session
.venv/bin/python -m scripts.seed
```

Then either **systemd**:

```bash
sudo cp deploy/recruitsage-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now recruitsage-bot
journalctl -u recruitsage-bot -f
```

Edit `User` and the paths in the service file first if your user or clone
location differ.

or **Docker**. The bot then runs without the venv, but the one-time setup above
still needs it:

```bash
docker compose up -d --build
docker compose logs -f
```

Either way, keep `data/` — it holds the alert history and the current refresh
token. Losing it means re-linking the session and re-announcing every open
posting.

## 💬 Commands

All replies are ephemeral — only you see them.

- `/pending` — postings still open that you have not applied to or skipped
- `/applied` — what you have marked as applied
- `/job <query>` — find a posting by company or role. A single match comes back
  with its buttons attached, which is how you mark a posting that predates the
  bot or that you scrolled past
- `/jobs` — every tracked posting, paged, showing your status on each
- `/status` — session health, when the portal was last checked, how much is
  being tracked, and your own totals
- `/config show` · `/config set` · `/config reset` — change behaviour without
  editing `.env` or restarting. Owner only, since anyone else could otherwise
  silence the whole server's reminders

Four settings can be changed at runtime: reminder offsets, active hours, poll
interval, and target batch. Values are validated before being saved, so a bad
one is rejected without disturbing what is running, and changes persist across
restarts. Everything else — Discord IDs, portal credentials — stays in `.env`,
because a bot that can reconfigure its own connection can disconnect itself.

## ⚙️ Configuration

Everything below is optional; defaults are shown.

| Variable | Default | Notes |
| --- | --- | --- |
| `TARGET_BATCH` | `2027` | Matched against `eligible_batches` |
| `ACTIVE_HOURS_START` | `07:00` | Window may wrap past midnight |
| `ACTIVE_HOURS_END` | `01:00` | |
| `NUDGE_OFFSETS_HOURS` | `48,24,6,2` | Hours before deadline |
| `POLL_INTERVAL_MINUTES` | `15` | How often the portal is checked |
| `TIMEZONE` | `Asia/Kolkata` | |

## 🧠 How it works

RecruitSage is a React app backed by Supabase. The bot signs in with the same
session your browser uses and reads the same tables the portal's own web app
reads, so it only ever sees what you can see.

- `jobs_posted` + `job_eligibilities` → postings open to your batch
- `job_availabilities.application_deadline` → when to remind you

The portal is used to *find* postings, and for nothing else. It is read-only,
and the bot never looks at anyone's application records.

The whole portal surface is two endpoints:

| Call | Why |
| --- | --- |
| `POST /auth/v1/token` | Renew your session |
| `GET /rest/v1/jobs_posted` | Read postings, with company, salary, eligibility, deadline and JD files |

## 🔒 Security and privacy

- **Postings with no batch data are shown anyway**, labelled
  "Not stated — shown just in case". Missing a real opening costs a placement;
  an extra alert costs a glance.
- **The refresh token in `.env` is as sensitive as your password.** It grants
  access to your placement account. `.env` and `data/` are gitignored — keep
  them that way, and treat whoever runs the VPS as someone who can read your
  portal data.
- **The portal is polled, not pushed.** A posting created two minutes after a
  poll is announced on the next one.
- **Deadline changes are picked up**, but a posting is only announced once.
- **Nothing leaves your machine** except requests to the portal and messages to your Discord server.

## 🧪 Development

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The scheduling rules and the portal parsing are the parts most likely to fail
silently, so they carry the most tests — including a property check that no
alert ever lands in quiet hours or after a deadline.

### Testing the alert path

Seeding marks everything as already announced, so announcements and buttons are
not exercised until a genuinely new posting appears. To watch the whole chain
now:

```bash
.venv/bin/python -m scripts.unseed              # list stored postings
.venv/bin/python -m scripts.unseed goldman      # re-queue one
```

It is announced on the next dispatch tick, within a minute, provided you are
inside active hours. Reminder history for that posting is cleared too, so it
behaves exactly like a fresh discovery.

## 📄 License

[MIT](LICENSE)
