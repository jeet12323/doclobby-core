# doclobby-core

Scheduling for clinics: a command bus, slot search, and double-booking prevented by the
database rather than by application code.

> **Private, and not yet licensed for use.** This repository is being prepared for an
> open-source release under Apache-2.0. Until the `LICENSE` file says so, no rights are
> granted. Nothing here should be copied or redistributed yet.

## Where this came from

This is not a new project with an old-looking history. It is the scheduling core of
[Doclobby](https://github.com/medcarecrew/doclobby), a WhatsApp-native appointment and
front-desk system built privately from 8 November 2026, extracted here **with its real
commit history** so the lineage is checkable rather than asserted:

```
git log --reverse --format='%ad %an %s' --date=short | head -3
```

Every commit, date and author is the original. The plan is to finish separating it from
the product, then open it.

## What it is for

Booking a scarce resource against a calendar, where being wrong is expensive. It happens
to be built for clinics, but the core carries no medical fields at all — that separation
is enforced by an import linter, not by convention.

Three things make it worth extracting:

**Double-booking is impossible, not merely prevented.** A Postgres exclusion constraint
over `(host_id, tstzrange(starts_at, occupied_until))` refuses the second booking. Fifty
concurrent requests for one slot produce exactly one booking, and the database is what
guarantees that — the application code is a second line of defence, never the only one.

**Every write is one named command in one transaction**, writing its state change, its
event and its outbox rows together. Nothing writes domain tables directly. That makes the
event log a complete record rather than a best effort.

**Reading then writing always locks or checks a version.** A caller that races loses
cleanly with a conflict, instead of overwriting someone.

## Status

Early, and honest about it. The API will change. It runs a real clinic's pilot as part of
Doclobby, but as a standalone library it is still being separated from the product: the
contracts and schema it ships with still carry things that belong to Doclobby rather than
to scheduling, and that pruning is the work in progress.

## Layout

```
packages/contracts/   commands, events, read models, error codes
packages/core/        the command bus, slot search, availability, booking lifecycle
packages/db/          schema and migrations, including the exclusion constraint
```

## Security

Scheduling software holds patients' names, phone numbers and visit times. See
[SECURITY.md](SECURITY.md) before reporting anything, and please do not open a public
issue for a vulnerability.
