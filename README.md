# delivery-bot

A Telegram bot that tracks parcels from your Gmail and Outlook mail: shop, courier, order number,
date ordered, international flag, pickup codes and links, plus a timeline of every update.
Marking a parcel collected archives its emails under a dated Gmail/Outlook label.

## Files
- `bot.py` – Telegram bot, mail checks, tracking checks, reminders, buttons
- `parse.py` – reads delivery details from emails (English and German)
- `store.py` – SQLite storage (`parcels.db`, created automatically)
- `mail_gmail.py` – Gmail source and archiving (`gmail_credentials.json`, `gmail_token.json`)
- `mail_outlook.py` – Outlook source and archiving (needs `OUTLOOK_CLIENT_ID`; forwarding to Gmail works without it)
- `dhl_tracking.py` – DHL tracking, no key needed
- `tracking.py` – optional 17TRACK tracking for other couriers (needs `TRACK17_KEY`)
- `config.py` – where state files live (`DATA_DIR`), `.env` loading, home countries, shop aliases

## What goes where
Everything the bot keeps lives in one folder, `DATA_DIR`:
- `.env` – your settings (see below)
- `retailers.json` – optional shop aliases (copy `retailers.example.json` to start)
- `parcels.db` – the database, created on first run
- `gmail_credentials.json`, `gmail_token.json` – Gmail access
- `outlook_token.json` – Outlook access (optional)

On your own machine, `DATA_DIR` is the project folder. With Docker it's `./data`.
This folder holds private data. It's git-ignored, so it's never committed. Back it up if you care about the history.

## The `.env` file
```
TELEGRAM_TOKEN=...          # from @BotFather
ALLOWED_CHAT_ID=...         # your Telegram chat id; only this chat can use the bot
HOME_COUNTRIES=DE           # comma-separated; parcels from these countries aren't flagged international
OUTLOOK_CLIENT_ID=...       # optional, for the Outlook source
TRACK17_KEY=...             # optional, for 17TRACK tracking of non-DHL couriers
```

## Shop aliases (`retailers.json`)
Some shops only send the order, and another company ships it. Map the sender fragment to the name you want shown:
```
{ "example-fulfiller.com": "Example Shop (shipped by example-fulfiller)" }
```
The key is matched against the sender's address and the subject. Leave the file out if you don't need it.

## Privacy: what leaves your machine
- **Telegram:** parcel summaries are sent to your chat through the Telegram Bot API.
- **DHL:** for DHL parcels, the tracking number is sent to DHL's public tracking page to get its status.
- **17TRACK (optional):** tracking numbers for other couriers are sent to 17TRACK. Off unless you set `TRACK17_KEY`.
- **Gmail and Outlook:** the bot reads your mail and, when a parcel is collected, adds labels or categories and moves the emails to the archive.
Nothing else is sent anywhere.

## Setup on your own machine
1. `pip3 install -r requirements.txt`
2. Create `.env` in the project folder (never commit it).
3. Put `gmail_credentials.json` (a Google OAuth *Desktop app* client) in the project folder, then run `python3 mail_gmail.py` once. It opens a browser to sign in.
4. Optional Outlook: `python3 mail_outlook.py` and follow the device-login prompt.
5. Run `python3 bot.py`. The startup messages say which tracking checks are on.

## Free hosting on Oracle Cloud (Always Free)
Oracle's Always Free tier includes an Ampere ARM VM (up to 2 OCPUs and 12 GB of memory) that's
enough for this bot. The image is multi-architecture, so it runs on ARM without changes.

1. Create an Oracle Cloud account at https://www.oracle.com/cloud/free/. It asks for a card to verify identity; Always Free resources aren't charged.
2. Create a Compute instance: image **Canonical Ubuntu**, shape **VM.Standard.A1.Flex** (set 2 OCPUs and 12 GB). Add your SSH public key.
3. Leave the VM's inbound rules alone. The bot only makes outgoing connections, so you only need SSH.
4. SSH in, then install Docker: `curl -fsSL https://get.docker.com | sudo sh` and add yourself to the group: `sudo usermod -aG docker $USER`, then log out and back in.
5. Copy the project and your `data/` folder (`.env`, `gmail_credentials.json`, `gmail_token.json`, optionally `outlook_token.json`, `retailers.json`) onto the VM.
6. Start it: `docker compose up -d --build`, then check `docker compose logs -f`.

Things to know about Oracle's free tier:
- **Idle reclamation:** Oracle may reclaim Always Free compute instances that stay under 20% CPU, memory, and network use over seven days. This bot is light, so it could meet that bar. Watch for the instance disappearing and check Oracle's current policy: https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm
- **Capacity:** ARM instances are sometimes "out of capacity" in a region. Retry later, or try a different availability domain.

## Setup with Docker (for hosting)
The bot only makes outgoing connections (Telegram, Gmail, Outlook, DHL), so it runs on any small
machine or VPS with Docker and needs no open ports.

1. Do steps 2–4 above on a machine with a browser. Gmail sign-in opens a browser, which a server doesn't have. Copy the resulting `gmail_token.json` (and `outlook_token.json`, if used) into `./data` on the server, next to your `.env`.
2. On the server, put the project folder there, plus `data/` with `.env`, `gmail_credentials.json`, `gmail_token.json`, and optionally `outlook_token.json`.
3. Start it: `docker compose up -d --build`
4. Watch it: `docker compose logs -f`
5. Stop it: `docker compose down`

If you need to do the Outlook device login on the server, run it there once:
`docker compose run --rm bot python mail_outlook.py`

The database is created in `./data/parcels.db` on first run. Keep that folder when you move or rebuild the bot.

## Using the bot
- `/list` – open parcels, with buttons. Checks mail and tracking first.
- `/all` – include collected parcels. Checks first too.
- `/show <id>` – one parcel and its timeline of updates.
- `/merge <keep> <other>` – join two parcels that are the same purchase.
- `/done <id>` – mark a parcel collected.
- `/ids` – open parcels with their numbers.

Each open parcel has buttons: ✅ Collected, 🔄 Check updates, 📜 Updates, 📬 Delivered, and links when there are any.

## Config to check
- `parse.py`: `START_DATE` (only mail from this date on is used) and `CARRIER_DOMAINS`.
- `.env`: `HOME_COUNTRIES`. `retailers.json`: shop aliases.
