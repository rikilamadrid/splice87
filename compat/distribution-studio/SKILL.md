---
name: distribution-studio
description: "SPLICE87 Distribution Studio: set up, schedule, publish and measure a brand's finished videos and posts on YouTube and Instagram through one tested engine with isolated brands. Use when the user says 'set up distribution for this new brand', wants to connect YouTube or Instagram accounts, import a collection, prepare a posting calendar, approve or launch posts, pause or stop publishing, find out why a post failed, get a growth report, bring in an existing publishing studio, or /distribution-studio. New brands start with publishing off."
license: MIT
compatibility: Part of SPLICE87 (repository root two folders up from this file). macOS for logins (Keychain) and schedules (launchd); Python 3.11+, ffmpeg, the vercel command for hosting.
metadata:
  version: "1.37.0"
  author: "Lamadrid Labs"
  repository: "https://github.com/rikilamadrid/splice87"
---

# distribution-studio (SPLICE87 Distribution Studio)

The instructions live once, in the repository root. This file routes to them.

1. Resolve this folder's link first, then take its grandparent: that is the SPLICE87 repository root. Run every
   command as `python3 <repository root>/scripts/distribution_studio.py <command>`, never relative to this folder.
2. Read `<repository root>/references/distribution-studio.md` and follow it. The engine already exists: never write a
   publisher, scheduler, ledger, login flow or dashboard for a brand.
3. Start with `brands`, then `next BRAND`. Everything done before is found again; continue from the step it names.
4. New brand: collect the name, the handles, the content folder, the platforms and the cadence, then `init`. Use
   `--like BRAND` to reuse decisions the founder already made for another brand.
5. Steps marked `[founder]` need the person: consent, passwords, approvals in their own words, and `launch`. Prepare
   everything around them, then ask once. Never answer for them, never ask for a secret in the chat.
6. Never publish to test. `rehearse` shows every decision and sends nothing.
