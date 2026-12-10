<div align="center">

# Metis Discord Bots

**Two Discord bots for the [Metis](https://github.com/f1shyondrugs/metis) community server.**
Invite tracking, Computer-Use styled welcome & boost cards, economy, leveling, moderation and tickets.

![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![discord.py](https://img.shields.io/badge/discord.py-2.x-5865F2?logo=discord&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-green)

<img src="previews/welcome.png" alt="Metis welcome card" width="720">

</div>

Adapted from the open-source **Pointer** Discord bots, rebranded for Metis and extended with invite tracking, new card rendering and a one-off server migration tool.

| Bot | Folder | systemd unit |
| --- | --- | --- |
| Community | `bots/community` | `metis-community-bot` |
| Moderation | `bots/moderation` | `metis-moderation-bot` |

---

## Features

### Community bot

- **Economy** – balance, daily, work, pay, beg, rob, fish, mine, profile (Metis Coin)
- **Leveling** – XP per message, level-up rewards, leaderboards
- **Jobs & shop** – passive income jobs, shop, inventory, item effects
- **Giveaways** – timed giveaways with requirements and role pings
- **Fun & utility** – misc commands, `/help`
- **NEW · Invite tracking** – resolves which invite (or the vanity URL) a member used, counts regular / left / fake (young accounts) / bonus invites
  - `/invites stats [user]` · `/invites leaderboard` · `/invites who <member>` · `/invites bonus <user> <amount>` (Manage Server)
- **NEW · Metis welcome & boost cards** – rendered welcome card on join (with inviter), animated boost card (GIF, "You’re Booster #N") on server boost, with a thank-you ping
  - `/testwelcome`, `/testboost` – admin test posts

### Moderation bot

- **Moderation** – ban/unban, kick, mute/unmute (timed), warn/warnings, clear, lock/unlock, say, modprofile, mod-log embeds
- **Tickets** – button-based ticket panel with transcripts to a log channel
- **TEMPORARY · `/migration`** – one-shot rename-only Pointer → Metis server restructure (see [Server migration](#server-migration-temporary))

---

## Card design

The cards borrow the look of Metis' **Computer Use** mode: when the agent controls a screen, Metis draws a glowing, animated edge around it with its cursor. The welcome and boost cards reuse that idea – a soft light band running along the rounded card border, the Metis cursor, a dot field and the Metis wordmark – on Metis' dark neutral palette (boost cards add a pink/violet/cyan iridescence).

Rendering is pure Pillow (`bots/community/utils/cards.py`), runs in `asyncio.to_thread` so the event loop never blocks, and boost cards are always animated GIFs and fall back to PNG only if rendering fails or the file exceeds the upload limit.

| Welcome | Boost (PNG fallback) | Boost (animated GIF) |
| :---: | :---: | :---: |
| <img src="previews/welcome.png" width="300"> | <img src="previews/boost.png" width="300"> | <img src="previews/boost.gif" width="300"> |

Regenerate the previews with `.venv/bin/python scripts/render_previews.py`.

---

## Setup

Tested on Ubuntu 22.04 with Python 3.10+.

```bash
git clone https://github.com/f1shyondrugs/metis-discord-bots /opt/metis-discord-bots
sudo /opt/metis-discord-bots/scripts/install.sh   # venv, system user, .env files, systemd units
sudo nano /opt/metis-discord-bots/bots/community/.env
sudo nano /opt/metis-discord-bots/bots/moderation/.env
sudo systemctl restart metis-community-bot metis-moderation-bot
```

`install.sh` is idempotent: it creates the `metisbots` system user, the virtualenv, `data/` + `logs/`, copies `.env.example` → `.env` (never overwrites), fixes ownership/permissions and installs + enables both units. Without a `DISCORD_TOKEN` the bots exit cleanly.

**Discord developer portal**

1. Enable the privileged intents **Server Members** and **Message Content** for both bots.
2. Invite with `bot` + `applications.commands` scopes.
3. Permissions:
   - **Manage Server** – invite tracking (reading invite uses)
   - **Manage Channels** + **Manage Roles** – `/migration` (moderation bot)
   - Moderation bot also needs Ban/Kick/Moderate Members/Manage Messages for its commands.

### Operating

```bash
systemctl status metis-community-bot metis-moderation-bot
journalctl -u metis-community-bot -f
sudo systemctl restart metis-moderation-bot
sudo /opt/metis-discord-bots/scripts/update.sh    # git pull, pip install, fix ownership, restart
.venv/bin/python scripts/selftest.py              # offline self-test (no login)
```

---

## Configuration

### Community bot – `bots/community/.env`

| Variable | Required | Description |
| --- | :---: | --- |
| `DISCORD_TOKEN` | ✅ | Bot token |
| `GUILD_ID` | ✅ | Guild for slash command registration |
| `LOG_CHANNEL_ID` | ✅ | Bot notification channel |
| `METIS_COIN_EMOJI_ID` | ✅ | Metis Coin emoji (legacy `POINTER_COIN_EMOJI_ID` still read) |
| `GIVEAWAY_PING_ROLE_ID` | | Role pinged for giveaways |
| `XP_ICON_ID`, `COIN_ICON_ID` | | Leaderboard emoji IDs |
| `WELCOME_CHANNEL_ID` | | Channel for welcome cards (disabled if unset) |
| `BOOST_CHANNEL_ID` | | Channel for boost cards (falls back to welcome channel) |
| `BOOST_ROLE_ID` | | Role that marks boosters (default: Nitro booster role) |
| `BOOSTER_ROLE_ID` | | Extra role granted on boost |
| `SERVER_DISPLAY_NAME` | | Name printed on cards (default `Metis`) |
| `INVITE_LOG_CHANNEL_ID` | | Join/leave invite log channel |
| `INVITE_FAKE_DAYS` | | Accounts younger than N days count as fake (default `7`) |

### Moderation bot – `bots/moderation/.env`

| Variable | Required | Description |
| --- | :---: | --- |
| `DISCORD_TOKEN` | ✅ | Bot token |
| `GUILD_ID` | ✅ | Guild for slash command registration |
| `LOG_CHANNEL_ID` | ✅ | Mod-log channel |
| `TICKET_CHANNEL_ID` | | Channel with the ticket panel |
| `TICKET_CATEGORY_ID` | | Category for new tickets |
| `TICKET_LOG_CHANNEL_ID` | | Ticket transcripts |
| `MIGRATION_ENABLED` | | `true` loads the temporary `/migration` cog (default `false`) |
| `MIGRATION_OWNER_IDS` | | Comma-separated user IDs allowed to run `/migration` (server owner always can) |

---

## Server migration (temporary)

`cogs/migration.py` restructures the Metis server once. It is **rename-only with no archive**: every existing channel keeps its messages and is renamed, re-topiced and moved into one of five categories (START HERE, METIS, COMMUNITY, OPEN TICKETS, STAFF). The server is renamed "Metis". It only runs in guild 1355251705649958922 for the server owner or `MIGRATION_OWNER_IDS`; the server-hub guild is never touched.

Only two leftover channels (forum `my-work`, announcement `events`) and two old categories (Support & Coding, Events & Engagement) are deleted, and only if they are completely empty (checked fresh via the API right before deleting). A channel with content is kept and moved to the end of COMMUNITY.

1. Set `MIGRATION_ENABLED=true` in `bots/moderation/.env`, restart the moderation bot.
2. `/migration status` – current state and last run.
3. `/migration preview` – dry run, attaches the full change list (old → new name, category, topic).
4. `/migration toggle` – arm apply/rollback.
5. `/migration apply confirm:METIS` – snapshots the server, then applies (auto-disarms after a clean run).

`/migration rollback confirm:ROLLBACK` (armed) restores names, topics, parents, positions, permission overwrites and the server name from the snapshot, and recreates deleted channels and categories.

**Remove it afterwards:** set `MIGRATION_ENABLED=false` and `sudo systemctl restart metis-moderation-bot` – the cog and its commands are gone.

## License

[MIT](LICENSE) © Das_F1sHy312. Based on the open-source Pointer Discord bots.
Bundled fonts (Geist, Geist Mono, Cinzel, Cormorant Garamond: SIL OFL 1.1; DejaVu Sans: Bitstream Vera license) keep their own licenses – see [`assets/fonts/LICENSES.md`](assets/fonts/LICENSES.md). Metis brand assets belong to the Metis project.
