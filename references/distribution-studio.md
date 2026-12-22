# Distribution Studio

One engine publishes for many brands. Each brand has its own accounts, logins, ledger, approvals, calendar, hosting and
readings. Every command names its brand; there is no default. All commands: `python3 scripts/distribution_studio.py --help`.

**Do not rebuild any of this for a brand.** If something is missing, add it to the engine in a SPLICE87 development session.

## Rules that never bend

- A new brand starts with publishing **off**. Linking an account is not permission to publish.
- `launch`, `clear-stop`, `link` and `disconnect` run only in a real Terminal, by the founder. Do not work around that.
- `approve`, `resume`, `release`, `retire` and `clear-copyright` record a decision **a person has already made**, with their name and their words. Never invent one, and never
  turn "go on" or an engineering permission into an approval. Seeing a still is not listening; a good meter is not an ear.
- Technical QC and SPLICE87's `final` review gate are measured, for every video. Nobody can approve them by hand. Still
  images have no such measurement: the founder's creative and caption approvals are their gates.
- Never edit `studio.sqlite`, another brand's folder, or a running studio outside the engine.
- Secrets go from the person to the Keychain. Never ask for one in the chat, print one or put one in a file.
- Platform rules change. Before onboarding, read the official pages listed below again.

## Set up a brand

1. `brands`, then `next BRAND` if it exists. Continue from the step it names; nothing is repeated.
2. Ask only for what is missing: name, handles, content folder, platforms, days and times. Then:

   ```
   python3 scripts/distribution_studio.py init my-brand --name "My Brand" --youtube mybrand --instagram mybrand \
     --root "/path/to/finished work" --output "/path/to/working folder" --timezone Europe/London --slots 12:00 18:00
   ```

   `--like OTHER-BRAND` copies time zone, cadence, approval rules, contact address and hosting account. It never copies an
   account, a login or a history. The full configuration is `assets/distribution/brand.template.json`.
3. Audio and fact approval are required. A brand without sound or claims can switch one off with `--no-audio "reason"` or
   `--no-facts "reason"`, in the founder's words.
4. Follow `next BRAND` until it says "Ready". It tells the founder's steps from yours.

| Step | Who | Command | Result |
|---|---|---|---|
| Contact address, hosting account | founder decides | `set BRAND hosting.contact=… hosting.account=…` | saved |
| Legal pages | agent | `pages BRAND`, then `--deploy` | four public addresses |
| Accounts | founder, in Terminal | `link BRAND youtube --client-json FILE`, `link BRAND instagram` | account id pinned |
| Check | agent | `doctor BRAND --live` | every line `ok` |
| Content | agent | `import-collection BRAND --folder DIR --id c001` | files hashed, copy to write |
| Review | founder | `check BRAND -v --qc`, `approve …` | nothing left under "needs" |
| Calendar | agent | `calendar BRAND c001 --start DATE`, then `--save` | dates |
| Rehearsal | agent | `rehearse BRAND` | what would happen, nothing sent |
| Ten-minute check | agent | `autorun BRAND on` | still sends nothing |
| Launch | founder, in Terminal | `launch BRAND c001` | approved posts go out at their times |

### Google (founder's hands, about once per brand)

1. Create a Google Cloud project for this brand. Enable **YouTube Data API v3** and **YouTube Analytics API**.
2. Google Auth Platform: External audience, the brand's name, the home, privacy and terms addresses from `pages`.
3. Publish the app **to production**. In testing, logins expire after seven days.
4. Create an OAuth client of type **Desktop app** and download its JSON. Keep it out of any repository.
5. `link BRAND youtube --client-json FILE`. Choose the brand's channel. Google shows a warning for an app it has not
   verified: the founder decides whether to continue. Then type the handle to pin the channel.

### Meta (founder's hands)

1. The Instagram account must be professional.
2. Create a Meta app with the Instagram API, for publishing and insights, and give it the addresses from `pages`.
3. Either Instagram Login (`instagram_business_basic`, `instagram_business_content_publish`,
   `instagram_business_manage_insights`; a 60-day token the engine renews from day 40), or a Meta Business system user
   (`instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`,
   `pages_read_engagement`).
4. `link BRAND instagram` and paste the token in the hidden prompt.

Instagram fetches media from a public address, so the engine hosts each post for a few minutes, checks every byte, and takes
it down again.

## Content

`import-collection --folder` reads finished files: `film.mp4`, with `film.jpg` or `.png` as its cover and `film.srt` as captions.
`import-collection --manifest` takes a collection written as `splice87.distribution.collection/1`, or an existing studio's (`--base DIR`
is the folder its paths start from). Media is only read. Then write in the collection file, for each item:

- `posts`: per platform `format` (`Short`, `Video`; `Reel`, `Carousel`, `Image`, `Story`), `title`, `text`, `hashtags`,
  `cite`, and for YouTube `flags.kids` and `flags.synthetic`.
- `facts`: `sourced`, `open` with its questions, or `not-applicable`. Only sources marked `citable` can appear in public.
- `music.mode`: `original`, `cleared`, `in-app`, `third-party`. A third-party recording is allowed only in a `Video`, which
  waits on YouTube, private and with no date, until the founder has checked its copyright (`clear-copyright`).
- `labels`: what you want to compare later, such as `opening` or `topic`.

Importing again keeps the copy. A changed file or caption reopens its own approval and nothing else. A post that was already
sent cannot be dropped or change format.

## Publishing

The ten-minute check sends a post only when all of this is true: launched, not stopped or paused, files unchanged, QC and
review gate passed, every approval bound to those exact files and that text, date due, account id matches, no such post on
the account, quota left. Otherwise it says why.

- `Video` is uploaded privately two days early, so copyright checks finish first; YouTube then publishes it at its time.
- Failures before anything is sent are retried after 5, 15 and 40 minutes, inside a 90-minute window. A post that misses its
  window is paused, never sent late.
- If the platform may have received a post, it is **never sent again**. The account is read until the post appears.
- A caption almost identical to one already on the account counts as the same post and is paused. Write a different one.
- Licensed in-app music and Story stickers cannot be sent by the API. The founder posts those; the engine finds them.

## Stop, pause, recover

| Situation | Do |
|---|---|
| Stop everything now | `stop --all`. One brand: `stop BRAND`. Videos waiting on YouTube are made private. |
| It prints `COULD NOT HOLD` | The founder makes that video private in YouTube Studio at once. |
| Hold one thing | `pause BRAND SCOPE`: `all`, `youtube`, `instagram`, a collection, an item or a post. `resume` undoes it, with the name and words of whoever decided. |
| "NOTHING WAS CHANGED" | The name does not exist, so nothing is paused. Run it again with an id from `check`. |
| A video on YouTube is replaced by a new cut | It is held by itself. `retire` it, the founder deletes the old upload in YouTube Studio, then `move` and `resume`. |
| Session or Mac interrupted | `next BRAND` and `check BRAND`. The ledger knows what was sent. |
| "Check the account" | Look on the platform. If the post is there, the next run records it. If not, after an hour: `release`, `move`, `resume`. |
| "Authorization must be renewed" | The founder runs `link` again. The pinned account cannot change. |
| "Another account" | Stop. The login belongs to someone else. Nothing was sent. |
| "The ledger was altered" | Stop, keep the file, tell the founder. Do not repair it. |
| Files offline | Connect the drive. Nothing is sent without it. |
| Quota or circuit breaker | It reopens by itself; `doctor` says when. |

`stop --all` covers brands in this engine. It lists protected studios that must be stopped in their own tools.
`doctor BRAND --live` is the first thing to run when anything looks wrong.

## Reports

Readings are taken 24 hours, 72 hours and 7 days after each post. `report BRAND [COLLECTION]` writes Markdown for people and
JSON for creative teams, with four things kept apart: measured, observations, not reported by the platform, and hypotheses to
test. A comparison needs three posts on each side, on the same platform, read at the same age. Present hypotheses as
hypotheses. Never fill a gap with an estimate.

Account readings and written reports are deleted after 29 days, and a platform's readings within 7 days of access ending. The
privacy page promises this; changing one means changing the other. The ten-minute check does it, and so does any command:
while a brand is paused for long, run `doctor BRAND` weekly. To keep findings, write the lesson down, not the figures.

## Bring in an existing studio

Never while it has something in flight, near a premiere, or without the founder. See `docs/distribution-studio.md` for the
compatibility table, the steps and the way back.

1. `protect SLUG --profile FILE` keeps its accounts out of reach of new brands. It changes nothing in the studio.
2. `migrate SLUG plan --profile FILE --ledger FILE --name NAME --timezone ZONE --root DIR … --output DIR --slots HH:MM …
   --old-schedule LABEL …` reports what would happen and writes nothing. Name every schedule the old studio has.
3. The founder agrees on a date. **Unload the old schedules first.**
4. `migrate SLUG apply`, with the same options, copies the ledger with publishing off. It refuses while an old schedule is
   loaded, and later runs stop if one comes back or if the old studio posted anything after the copy.
5. `doctor --live`, `rehearse`, then the founder launches. `migrate SLUG rollback` works until the first new post.

## Official pages (last read 2026-12-22)

- YouTube: [quota](https://developers.google.com/youtube/v3/determine_quota_cost),
  [upload](https://developers.google.com/youtube/v3/docs/videos/insert),
  [developer policies](https://developers.google.com/youtube/terms/developer-policies),
  [OAuth](https://developers.google.com/identity/protocols/oauth2)
- Instagram: [publishing](https://developers.facebook.com/docs/instagram-platform/content-publishing),
  [insights](https://developers.facebook.com/docs/instagram-platform/insights),
  [versions](https://developers.facebook.com/docs/graph-api/changelog)
- Vercel: [fair use](https://vercel.com/docs/limits/fair-use-guidelines). Whether a free plan covers a brand's use is the
  founder's decision; read the plan's terms.

Known limits on that date: 100 uploads a day per Google project; 100 API posts per 24 hours on Instagram (another passage of
the same page says 50); Instagram accepts JPEG only and its API cannot set the AI label, so a post that needs it goes up in
the app.
