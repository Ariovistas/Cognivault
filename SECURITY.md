# Security

Cognivault holds people's private notes, so it is built to stay on the machine it runs on.
This page explains what it protects against, what it doesn't, and how to report a problem.

## Reporting a vulnerability

Please open a private security advisory on the GitHub repository (Security tab, "Report a
vulnerability") rather than a public issue. Include the version (`cognivault --version`), steps to
reproduce and what you expected. You should get a reply within a week.

## Defaults

- **Local only.** `cognivault serve` binds to `127.0.0.1`. Docker Compose publishes the port on
  loopback only. Requests whose `Host` header isn't in `COGNIVAULT_ALLOWED_HOSTS` are refused, which
  blocks DNS-rebinding attacks from web pages.
- **First admin by setup code.** A fresh data folder has no accounts. The server prints a one-time
  setup code (also written to `bootstrap-code.txt` in the data folder with mode 0600); whoever enters
  it creates the first admin account, and the code stops working.
- **Sessions.** Passwords are hashed with scrypt and a random salt. Sessions are random tokens stored
  only as SHA-256 hashes, sent in an `HttpOnly`, `SameSite=Strict` cookie that expires after 12 hours.
  Set `COGNIVAULT_COOKIE_SECURE=1` behind HTTPS.
- **CSRF and origin checks.** Every state-changing request needs the `X-CSRF-Token` header that matches
  the session, and a cross-site `Origin` header is refused.
- **Sign-in rate limit.** After five failed sign-ins for one account within five minutes, further
  attempts for it are refused until the window passes. The setup code is limited the same way.
- **Browser headers.** A strict Content-Security-Policy, `X-Content-Type-Options: nosniff` and
  `X-Frame-Options: DENY` on every response.

## Permissions

Roles are per workspace: owners manage members and restricted documents, editors add and re-index
documents and review graph links, viewers read, ask and study. A document can be shared with the whole
workspace or restricted to named members.

Permissions are applied **before** retrieval (restricted chunks never enter the candidate set) and
checked **again** before an answer is returned, so a race with a grant change can't leak text. Study
items, graph mentions and evaluation results follow the same rules. The test suite covers each of these
paths for a viewer and a restricted document.

## Untrusted files

Uploaded files are treated as hostile:

- The file's real type is checked against its name (PDF header, DOCX zip structure, text encoding).
- DOCX archives are checked for entry count, expanded size and compression ratio before reading
  (zip-bomb guard).
- Parsing runs in a separate process with a memory limit and a timeout
  (`COGNIVAULT_PARSER_ISOLATION=1`, the default). A crash or hang fails that job, not the server.
- Uploads have a size limit and each workspace has a storage quota.
- Stored files are content-addressed; names from uploads are never used as paths.

## Untrusted text and prompt injection

Document text is data. The answer pipeline never follows instructions found inside documents, and the
sample library includes a planted injection to prove it: the evaluation checks that answers about that
document neither repeat nor act on the planted paragraph. With the LLM generator, evidence is passed in
a clearly delimited block, and every claim the model returns must cite evidence and pass the citation
validator before it is shown.

## Data handling

- All data lives in the data folder: one SQLite database and a file store. Nothing is sent anywhere
  unless you configure Ollama or an LLM endpoint, and then only the question and the selected evidence.
- Logs are JSON, contain request ids and timings, and redact tokens, passwords and keys. Document text
  and questions are not logged. The audit log records who did what, not what the documents say.
- Backups contain everything in the data folder. Store them as carefully as the data itself.

## What Cognivault doesn't do

- It doesn't terminate TLS. Put it behind a reverse proxy with HTTPS before exposing it beyond one
  machine, set `COGNIVAULT_ALLOWED_HOSTS` and `COGNIVAULT_COOKIE_SECURE=1`.
- It doesn't encrypt the database at rest. Use disk encryption.
- There is no single sign-on or multi-factor authentication.
- The demo accounts use a published demo password. Never run the demo on a reachable server.
