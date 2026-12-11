# Bank sync (Enable Banking)

The app can read your bank accounts directly through [Enable Banking](https://enablebanking.com), a licensed
account information service provider (AISP) under PSD2. The Cuentas page (`/accounts`) links a bank, shows
the consent and syncs movements; uploading Excel exports keeps working as before.

Everything in the data path is plain code: no model touches credentials, amounts, dates or the decision to
insert a row. Movements are categorised afterwards by the usual pipeline, exactly as if they came from Excel.

## What the app can and cannot do

The session is **read-only by regulation**: account information (AIS) and payment initiation (PIS) are
different services with different licences, and this app only implements the first. With the session nobody
can move money, set up direct debits, add payees, change limits or operate a card. The app never sees your
bank username or password: your browser goes to the bank's own page and the app only receives a one-time code.

Two honest limits:

- Read access is still sensitive. Whoever holds both the application key (`.pem`) and a session id can read
  movements until you revoke it. Keep the key outside the repository with mode `0600`.
- Data transits the aggregator, which states it does not store or cache it. Keep the app on localhost or
  behind authentication: it is the weakest link, not the bank.

The full reasoning, with sources, is in [`security-model.md`](security-model.md).

## Setup (the owner's two steps)

### 1. Register the application and keep the key outside the repo

1. Sign up at the Enable Banking Control Panel and create an application for the **production** environment.
2. Add the redirect URL of this app. The default is `http://localhost:3000/banking/callback`; set
   `ENABLE_BANKING_REDIRECT_URL` if you use another one. Enable Banking may require HTTPS here: if it rejects
   `http://localhost`, use an HTTPS name served by your reverse proxy (only your browser visits it, no port
   has to be opened to the Internet).
3. Let the browser generate the private key. It downloads a `.pem` named after the application id.
4. Move the key out of the repository and lock it down:

   ```bash
   mkdir -p ~/.config/budget-app
   mv ~/Downloads/<application-id>.pem ~/.config/budget-app/
   chmod 600 ~/.config/budget-app/<application-id>.pem
   ```

5. Set the two settings (environment variables or `.env`, which is never committed):

   ```
   ENABLE_BANKING_APP_ID=<application-id>
   ENABLE_BANKING_KEY_PATH=/home/<you>/.config/budget-app/<application-id>.pem
   ```

   `*.pem` is git-ignored as a second guard. The app warns once in the log if the key is readable by other
   users. In Docker, mount the key read-only (for example as a secret) and point the path at it.

Without both settings the Cuentas page shows a short "Cómo configurarlo" card and the rest of the app works
as before.

### 2. Activate restricted mode by linking your accounts

Without a contract, production only works in **restricted mode**: in the Control Panel choose "Activate by
linking accounts" and link your own accounts. The application can then read only those accounts, for
personal, non-commercial use. Then, in the app, open Cuentas, press "Conectar banco", pick your bank and
authorise in the bank's page (for Banco Santander, a redirect to Santander's authentication through Redsys).

Banco Santander has no sandbox at Enable Banking, so the first real test is with your own account in
restricted mode. The Spanish sandboxes are BBVA, Banco de Sabadell and the Mock ASPSP.

## How a sync works

`dashboard/banking/sync.py::run_sync` handles one account. The UI's "Sincronizar ahora" button and the
scheduled command call it:

1. Checks the pause after a rate limit and the daily budget (below) without calling the bank.
2. First sync: `strategy=longest` (full history the bank offers). Later: `strategy=default` with
   `date_from` = newest booked date minus 7 days; the overlap catches late-booked rows and the dedupe skips
   what is already stored.
3. Follows `continuation_key` until it is null, including empty pages that still carry a key.
4. Fetches the balances and stores the most useful one (closing booked first) in `accountbalance`.
5. Inserts only booked (`BOOK`) rows through `DatabaseManager.bulk_insert_with_dedupe`. Pending rows (`PDNG`)
   never reach `expense`.
6. Records a `syncrun` row with counts, the number of requests and the error code. Logs show counts and the
   first 8 characters of the account's identification hash only: never concepts, amounts, IBANs, session ids
   or response bodies.

New rows have `source = 'bank'`, `account_id`, and `external_ref` (the bank's `entry_reference`). The
dedupe key is `sha1("eb|" + identification_hash + "|" + entry_reference)`; without an entry reference it
falls back to the app's usual hash keyed by the account, and identical rows of one download are numbered.

Scheduled sync: run `uv run python -m dashboard.banking.sync` from cron or a systemd timer (hourly is fine).
It syncs every active account of an authorised connection whose last successful sync is older than
`BANKING_SYNC_HOURS` (default 12) and prints counts only.

### The 4-per-day limit

Without the user present, banks allow **4 data requests per account per 24 hours** (PSD2 RTS, Delegated
Regulation (EU) 2018/389, art. 36(5)(b)). How each bank counts the balances and transactions calls is not
documented, so the app counts **every request** (each transactions page and each balances call) against
that budget, for manual and scheduled runs alike: the manual button does not send PSU headers yet, so the
bank cannot tell you are present. A run needs at least 2 requests, so two runs a day (the default 12 hours)
use the whole budget. Over the limit the bank answers `429 ASPSP_RATE_LIMIT_EXCEEDED`; the app then pauses
that account for 6 hours and does not retry before.

### Consent: 180 days, then authorise again

Each bank sets the maximum consent (`maximum_consent_validity`); for Banco Santander and most banks it is
180 days. The app asks for the maximum. There is no refresh: when it expires you authorise again. A session
can also end early (`EXPIRED_SESSION`, `CLOSED_SESSION`, `REVOKED_SESSION`, for example after a new
authorisation elsewhere, since Redsys keeps one active session per user): the connection is marked "Hay que
volver a autorizar", sync stops, and the card offers "Volver a autorizar". From 15 days before expiry the
date is highlighted.

### Revoking

- In the app: "Desconectar" calls `DELETE /sessions/{id}` (which also closes the consent at the bank when
  the bank allows it) and marks the connection revoked. Imported movements stay.
- In your bank's app or website, in the third-party access settings.
- At Enable Banking's consent page (see their FAQ).

## Data model

Additive tables (`dashboard/banking/models.py`): `account` (durable, keyed by `identification_hash`, IBAN
last 4 only), `bankconnection` (one per bank, survives re-authorisations), `banksession` (the sensitive
session id), `accountsessionlink` (account uid per session), `accountbalance`, `syncrun`, and `authstate`
(single-use `state` for the callback, valid 30 minutes). New nullable `expense` columns: `account_id`,
`source`, `external_ref`, `transfer_group`; existing databases get them through `_ADDED_COLUMNS`.

## Known limitations

- **Balance per row.** The API does not guarantee a balance after each movement, so `expense.balance` of a
  bank row is rebuilt: the newest booked row gets the newest stored snapshot and older rows walk back by
  subtracting amounts. Without any snapshot (the balances call failed on the first sync) the rows get
  `0.0`, and later snapshots do not rewrite them.
- **Excel overlap.** The bank's concept text rarely matches the Excel export, so the first `longest` sync
  can duplicate the period already imported from Excel. Reconciliation (link instead of insert) is not
  built yet; until then, delete overlapping Excel rows or accept the duplicates.
- **Same-day order.** Rows of one day are ordered by their position in the bank's answer, assumed oldest
  first. If a bank answers newest first, intermediate same-day balances swap; end-of-day balances are right.
- **Budget inside one run.** The 4-request budget is checked before a run, not between pages. A first
  `longest` sync with many pages can go over it; if the bank then answers 429, the pages already fetched are
  dropped and the backfill starts again after the 6-hour pause.
- **Long gaps.** If no sync runs for longer than the history the bank serves without a new authorisation,
  `date_from` falls outside it and every run fails with `WRONG_TRANSACTIONS_PERIOD`: authorise again.
- **One runner.** Cron and the "Sincronizar ahora" button are not locked against each other; run them at
  different times.
- Pending movements are not shown anywhere yet; transfers between own accounts are not paired yet
  (`transfer_group` is reserved for it); only EUR is assumed in totals.
- `redirect_url` on `http://localhost` is unverified at Enable Banking.
- The bank list is limited to Spain (`ES`).
