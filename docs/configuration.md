# Configuration

Press `e` in AIHawk to change these on the screen. AIHawk reads `aihawk.yaml` in its folder, `~/.aihawk` by default. A missing file, or a missing key, takes the default below. Restart `aihawk` after you edit the file.

Loading a resume rewrites this file, and the rewrite drops the comments you put in it, so keep your notes elsewhere.

## One folder per person, and no screen

`AIHAWK_HOME` set to a folder makes that folder the AIHawk folder instead of `~/.aihawk`: one computer can keep a folder per person, each with its own CV, answers, store and browser profile. `AIHAWK_LIBRARY` set to a folder keeps the job database there, shared by every AIHawk folder, so it is downloaded once.

`aihawk-batch` runs AIHawk with no screen, for a program that applies on someone's behalf. Each command prints one JSON line:

- `aihawk-batch --home DIR setup --resume cv.pdf --goals "..." --places "Newark, Remote" --answer email=ana@example.com`: reads the resume, and turns on `strict_answers`, `auto_approve` and `headless`, with every walled site left for the person (`walled_sites: needs_you`).
- `aihawk-batch --home DIR search`: brings the job database up to date, finds the postings and scores three rounds of 100.
- `aihawk-batch --home DIR apply JOB_ID ...`: tailors the resume to each job and sends each one once, unattended. Run it only for jobs the person approved.
- `aihawk-batch --home DIR blocked`: the jobs that stopped for missing information, with what the form asked.
- `aihawk-batch --home DIR answer NAME VALUE`: keeps an answer for every later form. Send the job again after.

## A trial that sends nothing

With the environment variable `AIHAWK_DRY_RUN` set to anything, an application stops once the form is filled and the send control is found: the job is recorded as blocked, with a screenshot, and nothing reaches the employer. Every step the model took on the page is written to `data/trace.log`, with the account password hidden; `AIHAWK_TRACE` set alone writes that file for real applications too. For trying a site or a plugin with a test CV.

Every application, traced or not, adds its job, how it ended and a `== timing:` line to `data/trace.log`: the time in all, the model's share (turns, seconds a turn, tool calls, tokens), the browser's share by tool (`browser_type` is the typing) and the loop check. Traced, each model turn and each browser call has its own time too. The model is told to fill a whole page in one reply, so tool calls per turn well above one is the sign it does.

Every application also leaves a whole log in a folder of its own under `data/runs/`, and `aihawk --diagnose` reads them all: see [Finding out why forms fail](diagnosing.md).

## The models and their keys

Each model is named `provider/model`, as [LiteLLM](https://docs.litellm.ai/docs/providers) names it: `anthropic/claude-sonnet-5-5`, `openai/gpt-5-mini`, `gemini/gemini-3.5-flash`, `mistral/mistral-large-latest`, `ollama/qwen3:14b`. AIHawk calls that provider directly from this computer. Routers and resellers (OpenRouter, OrcaRouter) are refused.

A provider's key is read from its own variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `MISTRAL_API_KEY`, ...). Without one, AIHawk asks for it at the start, checks it with one tiny request, and keeps it in `keys.yaml` in the AIHawk folder, one line per provider, readable by you alone. The three models can come from different providers: each one's key is asked for. Ollama, LM Studio and vLLM need no key; Bedrock and Vertex AI use your cloud's own sign-in.

## Models that read no images

DeepSeek (`deepseek/deepseek-chat`, key in `DEEPSEEK_API_KEY`) and most local models read no pictures. With such a forms model, or `vision: off`, the form is filled from the page's text alone: the model is not given the screenshot tools, a picture another tool answers with is replaced by a note, and the model is told to read the page with `browser_snapshot` (each element's role, name, state and selector) and to check each step by reading it again. Everything else is as before, and the proof screenshot of each application is still kept for you.

What gets less reliable without pictures:

- **Custom dropdowns** (built from divs, not a `<select>`): the model opens them, reads the options from the next snapshot and clicks one. Sites that draw the options only on hover, or in a list that loads as you scroll, fail more often.
- **File uploads**: the upload itself is the same tool. Only the check differs: the model looks for the file's name in the text, and a site that shows the upload only as an icon looks unfinished to it.
- **Captchas** and anything only a picture explains (a slider puzzle, "click the traffic lights"): the form ends as blocked, never guessed.
- **Layout**: a field whose label is only placed beside it, with no `for`, `aria-label` or nearby text in the markup, is harder to match.

Try one with `AIHAWK_DRY_RUN=1` first: the form is filled and nothing is sent, and `data/trace.log` shows every step.

An endpoint that refuses a JSON schema for an answer (DeepSeek documents only plain JSON objects) is asked once and then for plain JSON with the schema in the instructions.

## A resume tailored to one job

Press `t` on a job. The forms model rewrites your resume for that posting: it may reorder, leave out and rephrase what your CV says, in the posting's words where your CV says the same thing, and nothing else. Each draft is then checked against your CV: a skill, a number, a tool or product name, a missing keyword the posting asked for, a changed job title, company, date or school, or a changed contact detail that your CV does not state refuses the draft, and the next one is told why. A draft that passes is scored again by the decision model; the drafts stop when the fit is 85% sure, stops rising, or after three. If no draft passes, your own CV goes with the job.

Before the check, a draft is held to your CV where nothing may change: your name and contacts, and each job, school and project the draft names written as your CV writes them (a draft that drops the en dash from a project's name, or rewrites a job's dates, is set right, not refused). A job the draft made up is dropped. A capitalised word the posting itself writes in lower case ("Software") is a plain word, not a claim; a plural your CV writes in the singular ("APIs" for "API") is stated.

### Your master profile

A one-page CV leaves things out. Give AIHawk a master profile holding all of it, once: every skill, tool, role, project, achievement, certification and school. Run `aihawk --profile FILE`, or press `m` in the app and give the file. Markdown or text with headings and bullets works best:

```markdown
# Skills
- Python, TypeScript, SQL
- Terraform, Kubernetes

# Experience
## Data Engineer · Initech · Milan · 2016-2018
- Moved 40 pipelines to Kubernetes.

# Projects
## Payments platform
- Built a payments ledger in Go.
```

YAML and JSON work in any shape (keys become headings, lists bullets, an entry with a title and a company a heading of its own), and so do a .docx or a PDF with text. It is kept as `data/profile/master-profile.md` in your AIHawk folder, never in this repository; giving another file replaces it.

For each posting, the items that share most words with it (and with what the fit found it asks for) are chosen by counting words, with no model call, up to about 6,000 characters; a smaller profile goes whole. The rewrite may bring them in: a skill, a bullet under its job or project, a project, or a job with its title, company and dates. The check accepts what your master profile states as it accepts what your CV states, and refuses anything neither states.

The PDF is typeset by [tectonic](https://tectonic-typesetting.github.io/en-US/install.html), which you install once; its first PDF fetches the LaTeX packages it needs. It is kept in `data/cvs/tailored/`, and it is the CV attached to that job's application. `i` shows its fit and where it is. Every resume made is kept in the `resume_variants` table of `data/jobs.db`.

The resume is always exactly one page, with nothing past its margins. After each PDF is made, its page count and the TeX log are checked; one that does not fit is set again tighter (the template's own 11pt type and 0.7in margins down to 10pt and 0.5in, with less space between parts), and at the tightest the least relevant lines are left out, from the end of the longest lists first, until it fits. Every job and school stays. A resume that cannot fit even then is refused, never sent; the tailored resume kept with the job is the one on the page. A job the model lists twice is refused by the check and shown once on the page; skills written as `Languages: Python, Go` are shown one labelled line each.

The template is a plain one-column page. To use your own, put a `resume.tex` beside `aihawk.yaml`: `\VAR{name}` prints a value, `%% for job in experience` and `\BLOCK{if ...}` are the logic, `%#` starts a comment. The values are `name`, `headline`, `contact_line`, `contact_items` (`text`, `url`), `contact` (`email`, `phone`, `location`, `links`), `summary`, `skills`, `skill_groups` (`label`, `items`), `experience` (`title`, `company`, `location`, `dates`, `bullets`), `projects` (`name`, `stack`, `bullets`), `education` (`degree`, `school`, `dates`, `details`), `other` (`heading`, `items`, read as `part['items']`) and `layout` (the type size, margin and spaces, in points and inches, that are tightened until the page fits: a template that uses them is tightened like the plain one, one that does not only has lines left out). Every value is escaped for LaTeX, so no text from a resume or a model can run a LaTeX command.

## Visa sponsorship and work authorization

Before your first applications AIHawk asks once whether you need visa sponsorship, and where you can work without it, and keeps the answers as `needs_sponsorship` and `work_authorization` in Your answers (Settings, `e`), where you can change them. Forms answer every sponsorship or work authorization question from those two answers alone, never from a guess. A question that assumes something untrue of you, such as "given that we sponsor your visa, could you relocate?" when you need no sponsorship, gets the form's N/A option or "N/A, I do not need visa sponsorship", never a bare yes. Left unanswered, a form that asks stops as missing information.

## When a job is scored again

Scoring is most of what a search costs, so a score is kept for as long as `data/jobs.db` is. Each score is kept with what it was asked from: your CV and the question (your goals and places). A job found again with the same CV and question takes its score back with no model asked. That covers a new search, a change of `exclude` or `max_age_days`, the same CV given again, a new version of AIHawk, a different `decision_model` and every migration of the store: none of them scores a job again.

A different CV, or places that change the question, can make earlier scores wrong. Then AIHawk asks once: "Score N jobs again?", with what it costs with your decision model (from LiteLLM's prices, an upper bound). Keep their scores costs nothing, and Escape keeps them too. Jobs never scored are scored either way. Your data lives in `~/.aihawk`, outside the code, so pulling a new version of AIHawk never touches it.

## What it costs

AIHawk counts the tokens of every model call and prices them with LiteLLM's price list. The details of each application, on `s`, say what it cost. A model LiteLLM does not price, such as a local one, is counted as a call of unknown cost.

Every call is also kept in the `usage` table of `data/jobs.db`: what it was for (reading your CV and planning the search, scoring, tailoring, filling a form), the job, the model, the tokens in and how many of them the provider read from its cache, the tokens out and the cost. `u` shows it, today and in all, by stage and for the latest applications and tailored resumes; `aihawk --usage` prints the same and exits. The count starts with this version: calls made before it are not in the table.

## The accounts it made

A site that needs a candidate account, such as Workday, gets one made with your email and the `account_password` from your answers. Which sites have one is kept in the `accounts` table of `data/jobs.db`, by host, so the next form on that site signs in instead of registering again. Nothing asks you to sign in by hand.

## Your answers

What the forms are told about you beyond the CV (email, phone, location, links, and anything you add) lives in the `answers` table of `data/jobs.db`, the SQLite file in the AIHawk folder. Press `e`, then "Your answers", to see, change or add them; an answer you gave is kept when a new resume is read. `email` and `mail_provider` (gmail or outlook) are the mailbox AIHawk opens for you to sign in to, asked at the start, after the resume, once each time AIHawk opens until a mailbox is connected, and again from "Your mail" in Settings; a site's code can only be read from a mailbox you are signed in to. AIHawk makes an `account_password` the first time it starts and keeps it there: the one password it uses on job sites that need an account, such as Workday, so you can sign in to those sites yourself. It is kept sealed, encrypted with a key in `data/secret.key`, and shown plain under "Your answers". The `answers.yaml` of earlier versions is read once, brought into the table and renamed `answers.yaml.imported`.

| Key | Default | What it does |
|---|---|---|
| `goals` | empty | What you are looking for, in your own words. The decision model reads it. |
| `database` | `https://huggingface.co/datasets/feder-cr/jobs/resolve/main/library/manifest.json` | Where the job database is: the URL of its `manifest.json`, or the path of a local one. AIHawk downloads into `data/library` the chunks the search's days need, the newest jobs first; after that, only what changed. |
| `max_age_days` | `15` | How many days back a search looks; "Posted within (days)" in Settings. AIHawk downloads only the part of the database these days need, all of it before the first search. The database holds the last 30 days, so a larger number finds nothing more. A posting its source does not date is dated by the day the database first saw it. |
| `model` | `deepseek/deepseek-flash` | Fills the application forms. It needs tool calls; a model that reads pictures is given screenshots too (`vision`). A small local model may not manage. |
| `quick_model` | `deepseek/deepseek-flash` | Writes the search plan from your CV, and the other short calls of a search. |
| `decision_model` | `deepseek/deepseek-flash` | Answers for each posting how sure it is that the job is in line with you, from 0 to 100, which makes the score from 1 to 5, with the keywords that match, the ones missing and any hard blockers; `i` shows them. Ten postings go in one request. |
| `api_base` | empty | The address of a provider that is not at its default one, by provider: `{ollama: http://192.168.1.20:11434}`. A router's address is refused. |
| `vision` | `auto` | Whether the forms model is shown screenshots of the page. `auto` asks LiteLLM whether the model reads images, and a model it does not know reads text only. `on` or `off` says so yourself, for example `on` for a local vision model. Off, the model reads the page as text: see "Models that read no images" below. |
| `max_typed_chars` | `300` | The longest text the browser is asked to type into a field, in characters: under a minute at 80 words a minute. A longer text is not typed: the model writes a shorter one. The model is also told to keep answers far shorter: a few words for a yes or no question, one or two sentences for a "why us". `0` means no limit. |
| `typing_wpm` | `0` | `0` types every text at once: the keys go in a couple of milliseconds apart, so a 300-character answer takes well under a second. From 10 to 140, the browser types at that many words a minute (five characters a word) with a person's rhythm instead: uneven gaps, faster when the hands alternate, the odd pause to think. The browser's own pace is about 35. |
| `short_typing_wpm` | `200` | How fast a short field is typed, in words a minute, from 10 to 300: a text of 60 characters or fewer, such as a name, an email, a phone number, a link or a city, which a person types from memory. The rhythm stays the same, only faster. `0` types it at `typing_wpm`. Only used when `typing_wpm` is not `0`. |
| `review_minutes` | `15` | How long each filled form waits for you before anything is sent. AIHawk shows every field with what it filled in: Enter sends it, `c` tells AIHawk what to change (the form is shown again after), `s` or Esc skips it. You can also fix a field in the browser window yourself and then press Enter. A form left unanswered this long is skipped, with a picture of it kept, and can be selected and sent again later. From 0 to 240; `0` sends without asking. |
| `headless` | `false` | `true` runs the applications with no browser window on the screen; the review still shows every field in AIHawk. A few application sites check for a hidden browser and may refuse or show a captcha, which ends that form unsent with why. Signing in to your mail, a site's emailed code, and `aihawk --record` still open a window. Turned on and off in Settings (`e`), as "Hide browser windows". |
| `auto_approve` | `false` | `true` sends every filled form without the review that `review_minutes` sets: the batch question (Enter on `a`) is the only one asked. A form the model could not finish, such as one asking for something your CV and answers do not give, or a visa or sponsorship question your answers do not settle, still stops unsent and is listed with why. Turned on and off in Settings (`e`), as "Auto-approve forms". |
| `strict_answers` | `false` | `true` guesses nothing: a required field your CV and answers do not answer ends the form unsent as missing information, naming the field, instead of getting the most plausible answer (a salary, a date, a yes to relocating, "Please see my attached CV"). A required statement other than the site's terms, privacy notice or a confirmation that the application is accurate is ticked only where your answers say so. For applying on someone else's behalf. `aihawk-batch setup` turns it on. |
| `max_browsers` | `5` | How many browser windows apply at once, each to its own job from the batch, best score first. From 1 to 8; `1` applies to one job at a time. Also in Settings (`e`), as "Windows at once". A batch opens fewer when the computer has less free memory (about 700 MB a window), never two windows for one company, and at most `max_per_site` on one application site's vendor (Greenhouse, Lever, Workday, Ashby and the like). The first window uses your browser profile; each other window gets a fresh copy of it at the start of every batch, so your mailbox sign-in reaches them all. Filled forms wait their turn for your review while the other windows keep going; the panel over the log shows what each window is doing. |
| `max_per_site` | `2` | How many of those windows may fill forms on one application site's vendor at once (Ashby, Greenhouse, Lever, Workday and the like), from 1 to 8. A batch that is mostly one vendor's jobs runs only this many windows, whatever `max_browsers` says: raise it to go faster, at the cost of that site seeing more forms from you at once. Still never two windows for one company. Also in Settings (`e`), as "Windows on one site". |
| `max_form_turns` | `400` | The most model turns one form may take. A form still unfinished then is ended unsent ("the form took too many steps") and left for you. Most single-page forms take under 16. A form going in circles is stopped well before this: the same call repeated, or six turns in a row that act on the page and change nothing (after three, the model is told what the page's validation says and to change tactic). From 5 to 5,000. |
| `max_form_tokens` | `4000000` | The most tokens one form may send to the model, in all its turns; one the service had cached counts for a tenth, about what it bills. Ended unsent past it, like `max_form_turns`. Older large page readings are cut to their start on every form (`AIHAWK_TRIM_READINGS=0` turns that off). Workday, Oracle, Eightfold, iCIMS, SuccessFactors, Taleo and the other sites behind a sign-in get the same caps. From 20,000 to 200,000,000. |
| `walled_sites` | `{workday: try, oracle: try, eightfold: try}` | What is done with a site that wants its own sign-in before its form: `workday`, `oracle`, `ycombinator` (Work at a Startup), `wellfound`, `linkedin`, `indeed`, `jobicy` (its sign-up hides the employer's link) `successfactors` (a company careers site on SAP SuccessFactors, found from its page) and `eightfold` (a `*.eightfold.ai` careers site; a posting whose Apply button Eightfold sends to another site, such as Workday, is applied to there). A posting on Jobicy, Wellfound or Work at a Startup is first looked up on the employer's own Greenhouse, Lever, Ashby or Workable board, and applied to there when the same posting is listed. `needs_you` opens no browser for it and lists it as not sent with "the site wants you to sign in"; `o` on the job opens it. `try` fills it like any other site. One word sets every site (`walled_sites: try`); a mapping sets each by name, `*` standing for those not named (`walled_sites: {oracle: needs_you}`). Unnamed sites are `needs_you`, except Oracle and Eightfold, tried within their lower caps (see `max_form_tokens`) with the way in learned once the agent gets through it, and Workday: its account is signed in to, or made with your email and the `account_password` from your answers, by code before the model starts, and the code Workday mails is read in your mailbox in a second browser window. A password Workday refuses is never tried twice (a few wrong ones lock the account): the job is left for you. |
| `theme` | `hawk` | The colours of the screen: `hawk` (dark) or `hawk-light`, AIHawk's own, or one of Textual's `nord`, `gruvbox`, `tokyo-night`, `catppuccin-mocha`, `dracula`, `textual-light`. Changed in Settings (`e`), under Look, where the screen takes it at once. |
| `filters.include` | empty | Title words to search for. With no `plan`, each word is one title. AIHawk asks for a resume until there is a CV and at least one of these. Reading a resume writes this and `plan`, and the Settings screen does not offer them: a different search comes from a different resume. |
| `filters.exclude` | empty | Whole words: a posting whose title has one of them is left out. |
| `filters.locations` | empty | Places a posting's location must name, as whole words. |
| `filters.countries` | empty | Countries. A posting in one of them passes. With `locations`, a posting that names one of those places passes only if its country is empty or one of these. |
| `filters.cities` | empty | Cities. A posting whose location names one ranks higher; others are not left out. |
| `filters.plan` | empty | The title plan, with `nodes` and `arcs`. Each node has an `id`, a `weight` and `forms`, the wordings with their weights; a node of weight 0 only conditions the arcs. Each arc has `when` or `unless` (a node or a phrase in the title) and `then`, a list of `target` and `multiplier`; the target `*` is the whole title. Empty: the plan is `filters.include`. |
