# RecruitSage alert bot

Watches the Thapar placement portal for postings open to a given batch and
alerts a Discord server before deadlines close — without pinging anyone at 4am,
and without pinging you at all once you have applied.

## How it works

RecruitSage is a React app backed by Supabase. The bot signs in with the same
session your browser uses and reads the same tables the portal's own web app
reads, so it only ever sees what you can see.

- `jobs_posted` + `job_eligibilities` → postings open to your batch
- `job_availabilities.application_deadline` → when to remind you
- `applications` → **whether you already applied**

That last table is why you mostly will not need the buttons: the bot checks
your real application status every 15 minutes and stops reminding you on its
own.

## Knowing when to stop alerting

Three signals, strongest first:

| Signal | Applies to | Set by |
| --- | --- | --- |
| Portal application record | You | Detected automatically |
| **I applied** button | Anyone in the server | One click |
| **Not for me** button | Anyone in the server | One click |

Buttons are per-person, so your reminders stopping does not stop your friends'.
Reminders `@`-mention only the people who have not settled a posting yet, and a
reminder with nobody left to mention is dropped rather than sent. Clicking the
same button again undoes it.

Only your own account is auto-detected. Doing it for friends would mean asking
them to hand over their portal login tokens, which is not worth it for one
click — so they use the buttons.

## When alerts arrive

Reminders fire at 48h, 24h, 6h and 2h before a deadline, clamped into your
active hours (default 07:00–01:00 IST):

- A reminder landing in quiet hours moves **earlier**, never later. A 03:00
  deadline is nudged at 00:59, because 07:00 would be four hours too late.
- Reminders that collapse onto the same moment are merged into one ping.
- A new posting found at 04:00 is held until 07:00 — unless its deadline falls
  before then, in which case it goes out immediately.
- A reminder whose slot already passed is dropped, not fired late.

## Setup

**1. Install**

```bash
pip install -r requirements.txt
cp .env.example .env
```

**2. Create the Discord bot**

At <https://discord.com/developers/applications>: New Application → Bot →
Reset Token, and copy the token into `DISCORD_TOKEN`.

Under **Bot → Privileged Gateway Intents**, enable **Server Members Intent**.
The bot needs it to work out who has not applied yet. Without it, reminders
fall back to pinging the whole role.

Invite it with the `bot` and `applications.commands` scopes, and the
**Send Messages**, **Embed Links**, and **Read Message History** permissions.

**3. Fill in the IDs**

Turn on Developer Mode in Discord (Settings → Advanced), then right-click to
copy IDs for `DISCORD_GUILD_ID`, `ANNOUNCE_CHANNEL_ID`, `BATCH_ROLE_ID` (the
role to ping, e.g. `@2027`) and `OWNER_DISCORD_ID` (yourself).

**4. Link your portal session**

```bash
python -m scripts.link_session
```

It walks you through copying the Supabase session out of your browser's local
storage, verifies it against the portal, and writes the refresh token to `.env`.
You do this once. Supabase rotates the token on every use and the bot persists
each new one, so the session keeps itself alive; if it ever does expire, the bot
DMs you and you rerun this command.

**5. Seed, so launch day is not a wall of messages**

```bash
python -m scripts.seed
```

Records every posting currently open as already announced. Without it, the
first run announces all of them at once. Deadline reminders still apply to
seeded postings — this suppresses the burst, not the reminders.

**6. Run**

```bash
python -m bot
```

## Deploying to a VPS

```bash
docker compose up -d --build
```

Keep the `data/` volume — it holds the alert history and the current refresh
token. Losing it means re-linking the session and re-announcing every open
posting.

## Commands

- `/pending` — postings still open that you have not applied to or skipped.
  Only you see the reply.

## Configuration

Everything below is optional; defaults are shown.

| Variable | Default | Notes |
| --- | --- | --- |
| `TARGET_BATCH` | `2027` | Matched against `eligible_batches` |
| `ACTIVE_HOURS_START` | `07:00` | Window may wrap past midnight |
| `ACTIVE_HOURS_END` | `01:00` | |
| `NUDGE_OFFSETS_HOURS` | `48,24,6,2` | Hours before deadline |
| `POLL_INTERVAL_MINUTES` | `15` | How often the portal is checked |
| `TIMEZONE` | `Asia/Kolkata` | |

## Things worth knowing

- **Postings with no batch data are shown anyway**, labelled
  "Not stated on the posting". Missing a real opening costs a placement;
  an extra alert costs a glance.
- **The refresh token in `.env` is as sensitive as your password.** It grants
  access to your placement account. `.env` and `data/` are gitignored — keep
  them that way, and treat whoever runs the VPS as someone who can read your
  portal data.
- **The portal is polled, not pushed.** A posting created two minutes after a
  poll is announced on the next one.
- **Deadline changes are picked up**, but a posting is only announced once.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The scheduling rules and the portal parsing are the parts most likely to fail
silently, so they carry the most tests — including a property check that no
alert ever lands in quiet hours or after a deadline.
