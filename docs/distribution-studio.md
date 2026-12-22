# Distribution Studio: compatibility, migration and security

How to use it is in [`references/distribution-studio.md`](../references/distribution-studio.md). This page is for whoever
maintains the engine or moves an existing studio onto it.

## What has been proven, and what has not

| | Evidence |
|---|---|
| Engine decisions (gates, duplicates, retries, stops, restart, clock changes, isolation, migration) | `tests/test_distribution.py`, simulated platforms |
| Reading three studios already in production | Copies of their real ledgers: chains verified, counts equal, published posts still shown as published |
| Requests accepted by YouTube, Instagram, Google login and Vercel **from this engine** | **Not yet verified.** The transport follows code that has published on real accounts, but this engine has not |
| `launchd` schedule, notifications, Keychain | Not covered by the tests |

A green test run is not a verified platform. After the first real account is linked, record what was seen here.

## Structure

`scripts/distribution/`: `brand` (configuration, isolation), `credentials`, `transport`, `adapters` with `youtube` and
`instagram`, `link`, `content`, `approvals`, `control`, `ledger`, `publish`, `hosting`, `health`, `analytics`, `schedule`,
`legacy`, `onboarding`, `cli`. Private data: `<data home>/distribution/`, one folder per brand.

**Adding a platform:** subclass `Adapter`, register it, add its id pattern to `brand.IDS`, its linker to `link.LINKERS`, its
figures to `analytics.KEYS`, and tests with a simulated service. All writes go through `Adapter.call`.

**Versions:** `splice87.distribution.brand/1` and `splice87.distribution.collection/1`. Unknown keys are refused. A change of
meaning needs a new number and a converter.

## Compatibility with studios built before the engine

| Part | Result |
|---|---|
| Ledger | Same tables, stored words and hash chain. Opens unchanged. |
| Logins | Same Keychain record names and fields. The service name is kept, so no new consent is needed. |
| Episode manifests (one item, two posts) | Converted; ids and declared SHA-256 kept. The music source must be stated once. |
| Piece manifests (one entry per post) | Converted; ids kept, `Essay` becomes `Video`, `requires` become open questions. |
| Calendar-driven studios | History only. Their editorial engine has no equivalent here and stays where it is. |
| Approvals | Kept in the ledger. Approvals of creative and sound carry over only if recorded in the same form; copy is approved again. |

## Migrating

One studio at a time, with the founder, when nothing is in flight. Migrate the one with least live history first.

1. `protect`, then `migrate SLUG plan`. Resolve every blocker.
2. Stop the old studio's schedule. Check that `launchctl print` no longer finds it.
3. `migrate SLUG apply`. It takes a consistent copy of the ledger, verifies the chain and the counts, and leaves publishing
   off. The old folder is only read.
4. `import-collection` its collections, `doctor --live`, `rehearse`. Compare with the old studio's own status.
5. The founder launches. `autorun SLUG on`.

**Way back:** `migrate SLUG rollback` sets the copy aside and the old schedule can be loaded again. It is refused once the new
engine has started a post, because the old ledger would not know about it and could send it twice.

**Two schedulers never serve one account:** `apply` refuses while an old job is loaded or if a name does not exist on this Mac.
Before every run and launch, the new engine checks the old jobs and the old ledger, and stops if a job is loaded, if that cannot
be checked, or if the old studio posted after the copy. The old studio knows nothing about the new one: loading its schedule
again stops the new engine, not the old one.

## Security and credential isolation

| Risk | Control |
|---|---|
| Posting to the wrong account | The account id is pinned at the first link, read back at connection and again just before writing. Any difference stops. |
| One brand using another's login | One Keychain service per brand; each record names the account it was made for; both are checked. |
| Two brands sharing something | Accounts, handles, Keychain service, hosting project, output and content folders are compared at every load. An unreadable neighbour stops the load. |
| Publishing without approval | Launch is per collection and tied to the accounts and approval rules. Each approval is tied to a SHA-256. |
| An agent launching by itself | `launch`, `clear-stop`, `link` and `disconnect` need an interactive terminal and a typed phrase. Approvals and `resume` need a name and that person's words. This stops mistakes and leaves a trace; it does not stop a program determined to imitate a person. |
| A stop that seems to work and does not | Unknown names are refused. Holds follow the ledger, not the manifests, and work even if another brand's configuration is broken. What could not be held is printed and alerted. |
| Hosted media staying public | Marked before it is uploaded, cleared after the post, retried by the next run; the deployment that carried it is removed too. |
| Secrets in logs | They never enter arguments, files or the ledger. Error text is redacted. |
| Data sent elsewhere | HTTPS to a fixed list of official hosts, no redirects. |
| Deploying to another hosting account | The logged-in account must equal the one configured. |
| Tampered history | Hash chain checked before each run. It shows accidental or partial edits; whoever controls the Mac could rewrite it whole. |

**Release gates:** the engine adds approvals and weakens none. `verify_export.py` and the SPLICE87 `final` review gate are
required for the same file, and `approvals.splice_gate` accepts no other value.
