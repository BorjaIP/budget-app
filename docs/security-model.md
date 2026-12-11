# Security model: what the bank connection is, and what it is not

How this app reads a bank account, what the session it holds can and cannot do, and where the honest
limits are. For the mechanics of the sync see [`banking.md`](banking.md).

## The short version

The app does not log into your bank. It sends your browser to **your bank's own page**, you identify
yourself there, and what comes back is a **read-only** permission for the accounts you ticked, with an
expiry date, revocable at any time. No operation that moves money exists behind that permission: moving
money is a different service, with a different licence, that this app does not implement.

## What happens when you press "Conectar banco"

1. The app asks Enable Banking for the bank list (`GET /aspsps`) and you pick your bank.
2. The app creates an authorisation request (`POST /auth`) with the requested expiry and the URL your
   browser must return to. It gets back a URL, and **your browser goes there**.
3. After the aggregator's own screen you land on **the bank's authentication page** (in Spain, the Redsys
   platform). You type your national ID and PIN, or approve it in the bank's app with biometrics. That
   page is not ours: it is the bank's.
4. The bank returns your browser with a single-use `code` in the URL. The app exchanges it for a session
   (`POST /sessions`).
5. The session records which accounts you authorised and until when. The app then reads movements and
   balances. Nothing else.

What the app stores from all that: a session identifier and the mapping of accounts. **Never your
username or your password**, because it never sees them.

## The three guarantees

**1. Your password does not pass through the app or the aggregator.** Authentication happens on the
bank's domain; the app receives a one-time code and then a session id. There is no field in the flow
where a username or password would go ([API reference](https://enablebanking.com/docs/api/reference/)).
Rule of thumb: if a screen asks for your bank password *inside* this app, it is not this app. The password
is only ever typed on the bank's page.

**2. The permission is read-only.** PSD2 separates account information (AIS) from payment initiation
(PIS); they are different services with different endpoints and, for PIS, a different licence. This app
uses `POST /auth` and `GET /accounts/...`; payments go through `POST /payments` and are not implemented
here ([API reference](https://enablebanking.com/docs/api/reference/)).

With that permission, neither the app, nor someone who stole the session, nor an agent handed the token
can:

- transfer money or schedule a transfer;
- set up or change a direct debit;
- add or modify payees;
- change limits, blocks or account conditions;
- operate a card;
- read accounts you did not tick at the bank;
- read your credentials, because they do not exist on this side.

That is not a promise of good behaviour: the capability is simply not in the token.

**3. You can cut it off, and it expires on its own.** "Desconectar" calls `DELETE /sessions/{id}`, which
also closes the session at the bank where the bank allows it. You can also revoke from your bank's app,
or from Enable Banking's consent page. The consent carries a `valid_until` and does not refresh itself:
at Banco Santander the ceiling is 180 days, and when it passes you authorise again. That is the law
working in your favour, not a bug.

## The limits, stated plainly

1. **Reading is still sensitive.** A read token over your bank history is intimate information. Whoever
   held **both** the application's private key (the `.pem`) and a session id could read movements until
   you revoke. That is why the key lives outside the repository with mode `0600`, and session ids never
   reach a log.
2. **Data transits the aggregator.** Enable Banking states it does not store or cache: it relays between
   the bank and your machine ([FAQ](https://enablebanking.com/docs/faq/)). The correct promise is "nobody
   keeps a copy of your movements", **not** "nothing leaves your bank at all".
3. **The weak link is the app, not the bank.** This app has no login. If it listens on your network,
   anyone on that network can open it and see your finances. Run it on `localhost`, or put a token or a
   password in front of it before connecting a real account.
4. **Phishing.** No protocol protects you if you type your bank password into a page that is not your
   bank's.

## What the interface must show

- Bank name and authorised accounts (last four digits of the identifier, never the full IBAN).
- "Solo lectura", next to the scope: accounts, balances, movements.
- The consent expiry, with a warning in the last 15 days.
- A "Desconectar" button that really revokes, plus the aggregator's consent page.
- A short paragraph with the flow, so the user knows which screen is the bank's and which is not.

## Sources

- Enable Banking API reference — separate AIS and PIS flows, `POST /auth`, `POST /sessions`,
  `DELETE /sessions`, payment endpoints. <https://enablebanking.com/docs/api/reference/>
- Enable Banking FAQ — does not store or categorise, user-revocable consents, four background fetches a
  day. <https://enablebanking.com/docs/faq/>
- Enable Banking, Spain — Redsys, one active session per user and TPP.
  <https://enablebanking.com/docs/markets/es/>
- Public bank list, `maximum_consent_validity` and `beta` per bank.
  <https://enablebanking.com/api/aspsps?country=ES>
- Commission Delegated Regulation (EU) 2018/389, art. 36(5)(b) — four accesses a day without the user
  present. <https://www.legislation.gov.uk/eur/2018/389/article/36/data.htm>
