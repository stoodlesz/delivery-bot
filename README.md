# delivery-bot

A Telegram bot that tracks parcels from your Gmail and Outlook mail: shop, courier, date ordered,
international flag, pickup codes and links. Marking a parcel collected archives its emails under
a dated Gmail/Outlook label.

## Files
- `bot.py` – Telegram bot, mail polling, reminders
- `parse.py` – reads delivery details from emails (English and German)
- `store.py` – SQLite storage (`parcels.db`, created automatically)
- `mail_gmail.py` – Gmail source and archiving (`gmail_credentials.json`, `gmail_token.json`)
- `mail_outlook.py` – Outlook source and archiving, needs `OUTLOOK_CLIENT_ID` (optional; forwarding to Gmail works without it)

## Setup on a new machine
1. `pip3 install google-api-python-client google-auth-oauthlib msal requests`
2. Create `.env` (never commit it):
   ```
   TELEGRAM_TOKEN=...
   ALLOWED_CHAT_ID=...
   OUTLOOK_CLIENT_ID=...   # optional
   ```
3. Put `gmail_credentials.json` (Google OAuth desktop client) in this folder, then run `python3 mail_gmail.py` once to sign in.
4. Optional Outlook: `python3 mail_outlook.py` and follow the device-login prompt.
5. Run `python3 bot.py`.

Secrets and state (`.env`, `*_token.json`, `gmail_credentials.json`, `parcels.db`, logs) are git-ignored and must be created on each machine.

## Config to check
- `parse.py`: `DOMESTIC_COUNTRIES` (currently Germany), `RETAILER_ALIASES` (ZAVA via shop-apotheke, Lucy & Yak).
