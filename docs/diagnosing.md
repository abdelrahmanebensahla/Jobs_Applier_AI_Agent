# Finding out why forms fail

Every application AIHawk makes, sent or not, leaves a log on this computer. This page is for whoever reads them to fix the code, a person or a coding agent.

## Start here

```
aihawk --diagnose            # the last 14 days; --days 30 for more
aihawk --run last-failed     # one application, step by step
aihawk --run 20261222-1543   # or any part of an id that --diagnose names
```

`--diagnose` also writes what it prints to `data/diagnosis.md`. It shows, in this order:

1. The sent rate by build. A build is a mark of the source files (after the commit, when AIHawk runs from a clone), so a fix shows as a new line with its own rate.
2. The causes, the costliest first: what their forms had in common (required fields left empty, requests the site refused, errors the code went past, browser calls that failed) and the ids of their logs.
3. Applications that never ended, and those that ended for a reason no code change mends (closed postings, sites left for you, no credit).
4. The errors of every run, sent ones included. An error on forms that were sent still cost turns.
5. Where the time went.

Work from the top cause: open two or three of its logs, find what they share, reproduce it with a local copy of `page.html` in `tests/forms/`, fix it, and compare the next build's rate.

## What a log holds

The logs are in `~/.aihawk/data/runs/<time>-<company>-<id>/`.

| File | What it is |
| --- | --- |
| `summary.json` | The outcome, cause, turns, tokens, cost, time by tool, errors, required fields left empty, refused requests and last calls. |
| `events.jsonl` | One line per event, in order. Written as it happens, so a crash loses nothing before it. |
| `page.html` | The page where the form stopped, without scripts and styles. |
| `controls.json` | Every control on it: tag, role, label, options, automation id. |
| `snapshot.txt` | The page as the model reads it. It also covers forms inside an iframe. |
| `network.json` | Requests that failed, and the site's answers to what the page sent. A form that shows no error often says why here. |
| `page.png` | A picture of it. |

The last five are kept only for an application not confirmed as sent.

The events: `start`, `route` (where the posting's form was found), `known` (site, vendor, settings), `opened`, `model` (each reply, what it was for, its tokens and time), `model_error`, `wait`, `call` (each browser call; `by_code` marks the code's own readings of the page), `page` (whether a turn changed the page), `told` (a correction given to the model), `mail`, `fields` (each field's label, and whether it is required and filled), `problem` (an error the code went past, with its traceback), `note`, `sent` (the send click and what the page said), `capture`, `end`.

## What is left out

The person's details from their answers and CV, the account password, mailed codes, API keys and sign-in tokens are replaced before anything is written, and pages of the mailbox are not kept. A field's log says whether it was filled, not with what. `page.png` is a picture and is not cleaned.

A detail that is in neither the answers nor the CV can still be in a log. Never commit one or attach one to an issue without reading it.

The latest 500 MB are kept whole. Older logs keep `summary.json` alone, for the latest 3,000 applications.
