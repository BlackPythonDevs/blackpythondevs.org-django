# Black Python Devs — Django site

A Django + Wagtail rebuild of [blackpythondevs.github.io](https://github.com/BlackPythonDevs/blackpythondevs.github.io),
carrying over the existing "Luminous Monolith" design system unchanged.

- **Django 5.2** + **Wagtail 7** for content management
- **PostgreSQL 17** for data, **Valkey 8** for cache and sessions
- **django-allauth** for passwordless accounts (email sign-in codes) with
  Discord as a connect-only integration that grants a community role
- **WhiteNoise** serves static files; media goes to S3-compatible object storage
  in production and the local filesystem in development

## Quick start

```bash
cp .env.example .env
docker compose up -d                      # db, valkey, and the web app

docker compose exec web python manage.py migrate
docker compose exec web python manage.py bootstrap_site
docker compose exec web python manage.py createsuperuser
```

The site is at <http://localhost:8000>, the CMS at <http://localhost:8000/cms/>.

To pull in the existing markdown content (41 posts, events, and pages) from the
static site repo:

```bash
docker compose exec web python manage.py import_content --source ../blackpythondevs.github.io
```

### Task shortcuts and reloading

Common commands are [mise](https://mise.jdx.dev) tasks — `mise tasks` lists
them, `mise run <name>` runs one, and `mise install` provides `uv` if it is not
already on the host. **Unprefixed tasks act on development; `prod-*` tasks act
on production.** See [Tooling and environments](#tooling-and-environments) for
how the two differ. The dev tasks are thin wrappers around `docker compose`;
nothing about development depends on mise.

In development the source is bind-mounted and `runserver` autoreloads, so **most
changes need no command at all** — Python, templates, and `static/` (WhiteNoise
runs with `WHITENOISE_AUTOREFRESH` in dev) are picked up on the next request.
The rest:

| Change | Command | Task |
| --- | --- | --- |
| Settings, or a wedged worker | `docker compose restart web` | `mise run restart` |
| `pyproject.toml` / `uv.lock` | `docker compose up -d --build web` | `mise run rebuild` |
| New migrations | `docker compose exec web python manage.py migrate` | `mise run migrate` |

Production bakes the code into the image, so there is no live reload — a change
to Python, templates, or static files means a rebuild (`mise run prod-deploy`, see
[Redeploying](#redeploying)). Two things reload without one:

| Change | Task |
| --- | --- |
| `Caddyfile` (bind-mounted read-only) | `mise run prod-caddy-reload` |
| Environment only, no new code | `mise run prod-gunicorn-reload` |

### Running outside Docker

Keep Postgres and Valkey in containers, run Django on the host:

```bash
docker compose up -d db valkey
uv sync
export DATABASE_URL=postgres://bpd:bpd@localhost:5432/bpd
export VALKEY_URL=redis://localhost:6379/0
uv run python manage.py migrate && uv run python manage.py bootstrap_site
uv run python manage.py runserver
```

## Tooling and environments

Two tools sit in front of Docker:

- **[mise](https://mise.jdx.dev)** is the task runner. Every task is defined in
  `mise.toml`, so `mise tasks` is the canonical list of what you can run.
- **[fnox](https://fnox.jdx.dev)** holds production secrets. They are
  age-encrypted in `fnox.toml` and injected as environment variables by
  `fnox exec --`, which is where the stack file's `${VAR}` interpolation reads
  them from. You only need it to deploy; development never touches it.

| | Development | Production |
| --- | --- | --- |
| Where it runs | your machine | the server |
| Stack file | `compose.yaml` (Docker Compose) | `compose.swarm.yaml` (Docker Swarm stack `blackpythondevs-prod`) |
| mise tasks | unprefixed: `mise run up`, `migrate`, `test` | `prod-` prefixed: `mise run prod-deploy`, `prod-migrate` |
| Django settings | `bpd.settings.dev` | `bpd.settings.production` |
| Configuration | `.env`, copied from `.env.example`; compose reads it automatically | `fnox.toml`, injected by `fnox exec`; `.env.production.example` lists every variable name |
| Secrets | none real — the dev defaults are public | age-encrypted in `fnox.toml`, never committed |
| `DEBUG` | on | hardcoded off in `production.py` |
| Code | bind-mounted, `runserver` autoreloads | baked into an image tagged with the git commit |
| Web server | `runserver` on <http://localhost:8000> | gunicorn behind Caddy, TLS from Let's Encrypt |
| Published ports | web 8000, Postgres 5432, Valkey 6379 | Caddy 80 and 443 only |
| Admin surfaces | `/cms` and `/django-admin` on localhost | `/cms` and `/django-admin` on the public domain |
| Email | printed to the console | SMTP through Forward Email |
| Media | local filesystem | `media_data` volume, or S3-compatible storage |
| Static files | WhiteNoise, autorefreshing | collected into the image at build time |

### Development environment

```bash
cp .env.example .env    # dev-only defaults; edit for Discord or CARTO keys
mise run up
mise run migrate
```

`.env` is gitignored. Its `SECRET_KEY` and database password are deliberately
throwaway values, so nothing in it needs protecting.

### Production environment

Production configuration lives in `fnox.toml`, which is gitignored and
per-host. It is decrypted with the age identity under `~/.config/fnox/` on the
machine that deploys; contributors without that key cannot read it, and do not
need to.

```bash
fnox list                          # which secrets are defined
fnox set POSTGRES_PASSWORD         # add or change one (prompts, hidden input)
mise run prod-config               # resolve the stack file; fails on anything missing
```

Keys in `fnox.toml` must match the variable names `compose.swarm.yaml` expects,
character for character. `SECRET_KEY`, `POSTGRES_PASSWORD`, `EMAIL_HOST`,
`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and `TS_AUTHKEY` are required; the
rest have defaults. Only `prod-deploy` and `prod-config` need fnox, because the
other `prod-*` tasks exec into a container that already has its environment.

## Management commands

| Command | What it does |
| --- | --- |
| `bootstrap_site` | Creates the page tree, site settings, and snippets. Idempotent. |
| `import_content` | Imports markdown posts, events, and pages from the static repo, pulling referenced images into the Wagtail image library. Matches on slug, so re-running updates rather than duplicates. |
| `import_foundational_supporters` | Loads the supporter roster from a CSV or JSON file. `--replace` makes the file the truth, clearing the old roster first; `--dry-run` parses and reports without writing. |

Seed data for the snippets lives in `fixtures/`, carried over from the static
site's `_data/` directory.

### Re-uploading the supporter roster

```bash
uv run python manage.py import_foundational_supporters supporters.csv --replace
```

CSV needs a header row with `name`, `year`, and ideally `email`; `status`
(`listed` / `anonymous` / `pending`) and `note` are optional. JSON works too,
either as a flat list of those keys or the year-keyed shape in
`fixtures/foundational_supporters.json`.

**Include emails.** A supporter with an email gets an unverified account they
claim themselves — they sign in with an emailed code, allauth verifies the
address on the way through, and their whole support history is already
attached. A name with no email gets a placeholder account on a reserved
`.invalid` domain that nobody can sign into; re-importing that person later
*with* an address upgrades the same account rather than duplicating them, so
their earlier years follow along.

`--replace` deletes every support record, then removes placeholder accounts
left with nothing attached. Real accounts are never deleted — a member who also
donated keeps their account. The whole import is one transaction, and rows are
validated before anything is written, so a bad line aborts cleanly instead of
leaving a half-replaced roster.

## Content model

Everything the old site kept in `_data/*.json` is now editable in the CMS.

**Page types**

| Model | Purpose |
| --- | --- |
| `home.HomePage` | Hero, principles grid, latest posts, sponsor strip |
| `home.AboutPage` | Story, presence map, leadership roster |
| `home.SupportPage` | Donation widget, partners, foundational supporters, pitch deck |
| `home.StandardPage` | Generic content (code of conduct, sponsorships, ambassadors) |
| `blog.BlogIndexPage` / `blog.BlogPage` | Paginated news with tags and authors |
| `events.EventIndexPage` / `events.EventPage` | BPD events plus the sponsored-events record |

**Sponsored events** (`events.SponsoredEvent`) carry a `status`
(requested → approved → completed → cancelled) and a `paid` flag. Only
**completed** sponsorships appear on the public events page; requested, approved,
and cancelled ones stay internal to the CMS. Completed-but-unpaid entries still
show, carrying a "community" badge for non-monetary support (visibility,
volunteer time). The `amount` and `notes` fields are internal and never render.

**Snippets** — `Author`, `Leader`, `Partner`, `FoundationalSupport` (a user's $200+ support in one year, with a listed / anonymous / pending status; imported supporters hold unverified placeholder accounts on a `.invalid` domain until they claim them).

**Corporate sponsors** (`corporate_sponsorships.Sponsor`) are managed by the Executor group from their own console at `/corporate-sponsors/` (the old `/sponsors/` paths redirect there), not from Wagtail. Active ones appear in the home-page sponsor strip; contract amounts and contacts never render publicly.

**Site settings** (Wagtail Settings menu) — navigation, announcement toast,
social links, footer copy.

Page bodies are StreamFields. Blocks include headings, rich text, images,
quotes, embeds, iframes (for the Canva deck and presence map), callouts, and the
four-up card grid used for "Our Principles".

## Membership and accounts

Membership is **passwordless**. At `/become-a-member/` a visitor enters an email
address; allauth emails a verification code, and from then on they sign in with
a fresh code each time — no password is ever set. Signed-in members get a member
area at `/members/`.

**Discord is connect-only.** It is never a sign-in method (`is_open_for_signup`
returns `False` in `users/adapters.py`, and email authentication is disabled, so
a Discord login can't be matched to an account). A member connects Discord from
`/members/`; if `DISCORD_GUILD_ID`, `DISCORD_BOT_TOKEN`, and
`DISCORD_MEMBER_ROLE_ID` are set, `users/signals.py` adds them to the server and
grants the role that permits posting (`users/discord.py`). With those unset,
connecting just links the account and members follow the plain invite link.

Setup: register a Discord application, add the redirect
`<base>/accounts/discord/login/callback/`, and create a Social Application in the
CMS (Snippets → Social applications) with the client id and secret. For the
auto-join, invite a bot with the *Manage Roles* permission whose role sits above
the member role in the server hierarchy.

### Clearing a "too many attempts" lockout

Sign-in codes are rate-limited (see `ACCOUNT_RATE_LIMITS` in
`bpd/settings/base.py`) to keep anyone from spamming a member's inbox. A member
who requests codes too often sees a "Too many sign-in attempts" message instead
of a fresh code. The message deliberately does not say a login failed: this
site is passwordless, so there may have been no failed login at all.

When a member reports this and confirms they really are the account holder, a
maintainer clears their request-login-code counter. **Run this on production
only**, from a machine with `fnox` set up; substitute the member's email address
for the example one so it is hashed in place and never printed. allauth hashes
the **lowercased** address, so the snippet lowercases it — pass the address as
typed and the command normalises it:

```bash
mise run prod-manage -- shell -c "
import hashlib
from django.core.cache import cache
h = hashlib.sha256('member@example.com'.lower().encode()).hexdigest()
print(cache.delete_pattern(f'allauth:rl:*{h}*'))
"
```

The pattern is scoped to that member's email digest, so only their counters are
deleted — never widen it to `allauth:rl:*`, which would lift the abuse
protection for everybody at once. The command prints the number of keys removed;
the member can then request a new code immediately.

In production, `ALLAUTH_TRUSTED_PROXY_COUNT = 1` (in
`bpd/settings/production.py`) makes allauth use the client address Caddy appends
to `X-Forwarded-For`. The per-IP limit therefore belongs to the real visitor,
not Caddy's container address, which every request used to share. Caddy is the
only trusted proxy; clients cannot bypass the limit by spoofing earlier
`X-Forwarded-For` entries.

Two things this does **not** clear, so try again after a few minutes if the
member is still blocked and only reach for the cache when the lockout persists:

- **Per-IP limits.** `request_login_code` is limited to `3/5m/ip` as well as
  `1/1m/key`, so people behind the same NAT or corporate address share the IP
  rule. This per-email pattern does not touch it; the address's five-minute
  window has to expire before another code can be requested.
- **The code-entry attempt counter.** Three wrong codes ends the login attempt
  (`ACCOUNT_LOGIN_BY_CODE_MAX_ATTEMPTS`); that count lives in the member's
  session, not the cache, and resets on its own when they start a fresh login.

## Permissions

The `wagtailcore` migrations create the standard `Editors` and `Moderators`
groups, managed under Settings → Groups in the CMS. Accounts created through
allauth belong to no group, so they have site access but no CMS access; grant
CMS rights by adding a user to a group.

## Static files and media

Static assets (`static/`) are served by WhiteNoise in every environment, so dev
behaves like production. `collectstatic` runs at image build time in the
production stage, producing hashed and pre-compressed files.

User uploads are separate. In development they land in `media/` on the local
filesystem. In production, setting `AWS_STORAGE_BUCKET_NAME` switches Wagtail's
images and documents to S3-compatible object storage via django-storages — AWS
S3, Cloudflare R2, Backblaze B2, DigitalOcean Spaces, or MinIO (set
`AWS_S3_ENDPOINT_URL` for non-AWS providers). With the variable unset,
production falls back to the local filesystem — Caddy serves that volume at
`/media` — so nothing breaks before storage is provisioned.

## Deployment

Production runs the same four services behind [Caddy](https://caddyserver.com),
which terminates TLS and gets Let's Encrypt certificates automatically — no
certbot, no renewal cron. Only Caddy publishes ports; Postgres and Valkey stay on the
internal Docker network.

It runs as a single-node Docker Swarm stack, which is what lets a redeploy
replace `web` without downtime. The host needs `mise run prod-init` once
(`docker swarm init`); after that, `mise run prod-deploy` does everything.

```
          :80/:443
  Caddy ──── public site, /cms and /django-admin included
    │
  web   gunicorn, bpd.settings.production (DEBUG = False)
    ├── db      postgres:17
    └── valkey  valkey:8
```

**Before the first deploy**, point `A` (and `AAAA`) records for the apex and
`www` at the server, and open ports 80 and 443. Port 80 has to stay open —
renewals use it too.

Secrets live in `fnox.toml` and are injected as environment variables by
`fnox exec`, which is where the stack file's `${VAR}` interpolation reads them
from — see [Production environment](#production-environment).
`.env.production.example` documents every variable name; `docker stack deploy`
has no `--env-file`, so fnox is the supported way to supply them.

Outbound mail goes through [Forward Email](https://forwardemail.net). The only
secret to fill in is `EMAIL_HOST_PASSWORD` — generate it per alias from the
Forward Email dashboard ("Generate Password"), and note that it is shown once.
`EMAIL_HOST_USER` is the full alias address, not a bare username. Sign-in codes
ride this path, so `EMAIL_HOST`, `EMAIL_HOST_USER`, and `EMAIL_HOST_PASSWORD`
are required rather than defaulted: the deploy aborts if any is missing,
because the alternative is a stack that passes its healthcheck while no one can
log in.

```bash
mise run prod-deploy
mise run prod-migrate
```

Verify what the stack file resolves to before deploying, which fails loudly on
anything missing:

```bash
mise run prod-config
```

`DOMAIN` is the single source of truth: it sets the certificate hostname,
`ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, and `WAGTAILADMIN_BASE_URL`. It
defaults to `blackpythondevs.org`, so a missing or half-filled env file can't
quietly fall back to `localhost` and 400 every request; override it to deploy a
staging host. `SECRET_KEY` and `POSTGRES_PASSWORD` have no defaults on purpose —
the deploy refuses to proceed without them. There is no `DEBUG` setting to get
wrong: `production.py` hardcodes `DEBUG = False`.

Verify the security posture at any time with:

```bash
mise run prod-check
```

### Admin access

Both admins are public for now. `/cms` (Wagtail) is open to members of
Leadership Council, Leadership and Executor, who can add and edit pages and
manage images and documents but not publish; superusers publish. Grant it by
adding someone to one of those groups. `/django-admin` needs `is_staff`, and
restricting it to the tailnet is tracked in
[#50](https://github.com/BlackPythonDevs/blackpythondevs.org-django/issues/50).

### Trying it locally under the real hostname

Set `CADDY_TLS_INTERNAL="tls internal"` and Caddy signs with its own local CA
instead of contacting Let's Encrypt — a failed validation from a machine the
domain does not point at would otherwise count against a rate limit of five per
hour for the domain.

```bash
CADDY_TLS_INTERNAL="tls internal" mise run prod-deploy
curl -k --resolve blackpythondevs.org:443:127.0.0.1 https://blackpythondevs.org/
```

`--resolve` points curl at the local stack without touching `/etc/hosts`. Leave
the variable unset on the server; production issues real certificates.

### Loading a database dump

`pg_dump` custom-format dumps (`.dump`) restore with `pg_restore`, not `psql`:

```bash
docker exec -i $(docker ps -q -f name=blackpythondevs-prod_db | head -1) pg_restore -U bpd -d bpd --no-owner --no-privileges --clean --if-exists < bpd.dump
```

The dump carries the `CustomImage` rows but not the uploaded files, so on a
fresh `media_data` volume every blog and event header image points at a
`/media/...` path with nothing behind it. The originals are checked into
`static/images/`, so restoring them needs no backup:

```bash
mise run prod-manage -- restore_media --dry-run   # report, change nothing
mise run prod-manage -- restore_media
```

It copies each file back under the exact name the database already records — no
rows are rewritten — and drops the stale rendition rows so Wagtail regenerates
the resized versions on the next request. Images already in storage are skipped,
so re-running it is safe. Anything uploaded through the CMS since the export has
no counterpart in `static/images/` and is reported as unmatched; that needs a
real backup of the volume.

### Redeploying

```bash
git pull
mise run prod-deploy
mise run prod-migrate
```

Production runs as a Docker Swarm stack (`compose.swarm.yaml`). `prod-deploy`
builds the image, tags it with the git commit, and rolls `web` out start-first:
the new container must pass its healthcheck before the old one stops, so the
site stays up. It does not migrate — run `prod-migrate` afterwards, and keep
schema changes backward-compatible, since the new code runs briefly against the
old schema. `mise run prod-rollback` reverts to the previous image.

Static files are collected into the image at build time, so a rebuild is all
that ships new CSS. The `caddy_data` volume holds issued certificates — keep it
across deploys, since Let's Encrypt rate-limits repeat issuance for a domain.

## Settings layout

```
bpd/settings/base.py         shared configuration
bpd/settings/dev.py          DEBUG, console email, debug toolbar   (manage.py default)
bpd/settings/test.py         FakeValkey cache, no collectstatic     (pytest default)
bpd/settings/production.py   HSTS, S3 media, SMTP, manifest static (wsgi.py default)
bpd/settings/local.py        optional, gitignored, imported by dev.py
```

## Tests

Tests run the cache against FakeValkey (fakeredis, in-process), so only a
Postgres server is needed:

```bash
docker compose up -d db
export DATABASE_URL=postgres://bpd:bpd@localhost:5432/bpd
uv run pytest
```

Coverage includes the bootstrap being idempotent, every page type rendering,
blog pagination and tag filtering, the allauth pages (which render without a
`page` in context), the FakeValkey cache round-trip, and the production storage
switch.

## Notes on the port

- Templates were ported from Jinja2 to the Django template language; `bpd.css`
  and the design system are unchanged apart from one absolute `/assets/` URL in
  the hero background, made relative so it survives static file hashing.
- The jQuery language switcher was dropped — the site is single-locale for now.
  `wagtail-localize` is the path back to multi-language if needed.
- Base templates use `{% firstof %}` rather than chained `default:` filters,
  because filter *arguments* raise when `page` is absent from the context.
