<div align="center">
<picture>
  <source media="(max-width: 374px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-small-dark.gif">
  <source media="(max-width: 374px)" srcset="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-small-light.gif">
  <source media="(max-width: 1239px) and (prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-phone-dark.gif">
  <source media="(max-width: 1239px)" srcset="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-phone-light.gif">
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-dark.gif">
  <img alt="AIHawk. An animation: the app starts from a terminal and narrows 10 million job postings to the 25 that fit a resume; you pick three and say yes once; a Firefox window fills each form and submits it; the app shows them sent. An illustration, with invented companies and an invented person." src="https://raw.githubusercontent.com/feder-cr/Jobs_Applier_AI_Agent/main/assets/banner-light.gif" width="100%">
</picture>
<h3 align="center">An AI job application bot: automated job search, then it auto-applies to the jobs that match your resume, while you sleep.</h3>

<sub>FEATURED IN</sub><br>
<a href="https://www.businessinsider.com/aihawk-applies-jobs-for-you-linkedin-risks-inaccuracies-mistakes-2024-11"><b>Business Insider</b></a> ·
<a href="https://techcrunch.com/2024/10/10/a-reporter-used-ai-to-apply-to-2843-jobs/"><b>TechCrunch</b></a> ·
<a href="https://www.semafor.com/article/09/12/2024/linkedins-have-nots-and-have-bots"><b>Semafor</b></a> ·
<a href="https://www.wired.it/article/aihawk-come-automatizzare-ricerca-lavoro/"><b>Wired</b></a> ·
<a href="https://www.theverge.com/2024/10/10/24266898/ai-is-enabling-job-seekers-to-think-like-spammers"><b>The Verge</b></a> ·
<a href="https://www.vanityfair.it/article/intelligenza-artificiale-candidature-di-lavoro"><b>Vanity Fair</b></a> ·
<a href="https://www.404media.co/i-applied-to-2-843-roles-the-rise-of-ai-powered-job-application-bots/"><b>404 Media</b></a>
</div>

---

## How it works

Give it your resume. The job search finds the postings that fit, you pick, and it fills in and sends each job application on the company's own form.

| Step | What happens |
|---|---|
| **1. Reads your resume** | Turns it into a search: the titles, the skills and the places that fit you. |
| **2. Searches** | Millions of postings of the last 30 days from 37 public sources, rebuilt every five hours, searched on your computer. |
| **3. Scores** | Asks of every posting, against your resume, one question: is it in line with you? How sure the answer is makes the score, from 1 to 5. 50 jobs to a page, the next one ready while you read this one. |
| **4. You pick** | Select the jobs you want and say yes once. Press `t` on one first to tailor your resume to it (see below). |
| **5. Applies** | First a quick check that the posting is still open, on the sites where that can be told without a browser. Then a real Firefox opens the company's form, fills every required field, attaches your CV and sends. |
| **6. Keeps the answer** | What each page said, with a screenshot, for every application. |

---

## Install

**What you need:** an API key from any AI provider, or a model running on your own computer. AIHawk calls the provider straight from your machine through [LiteLLM](https://github.com/BerriAI/litellm): no router or reseller in between. Anthropic, OpenAI, Gemini, Mistral, DeepSeek, Groq, Bedrock, Azure and Ollama all work. Each application costs a few cents on a hosted model.

Pick the models in `~/.aihawk/aihawk.yaml`, one per role ([details](docs/configuration.md)):

```yaml
model: deepseek/deepseek-flash           # fills the forms: needs tool calls; reads screenshots when it can
quick_model: deepseek/deepseek-flash     # reads the resume, plans the search
decision_model: deepseek/deepseek-flash  # scores each posting against your CV
```

A model that reads no pictures, such as DeepSeek, fills the forms from the page's text alone:

```yaml
model: deepseek/deepseek-chat
quick_model: deepseek/deepseek-chat
decision_model: deepseek/deepseek-chat
```

Set the provider's own variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, ...), or paste the key when AIHawk asks. For a local model, name it `ollama/<model>` and no key is needed.

Windows, in PowerShell:

```powershell
irm https://raw.githubusercontent.com/abdelrahmanebensahla/Jobs_Applier_AI_Agent/main/run.ps1 | iex
```

Linux, and macOS (on a Mac AIHawk finds and scores the jobs, but cannot send applications yet: its browser has no Mac version):

```bash
curl -LsSf https://raw.githubusercontent.com/abdelrahmanebensahla/Jobs_Applier_AI_Agent/main/run.sh | sh
```

The first start downloads about 250 MB and takes a minute or two; after that it opens in seconds, also without a connection. Nothing else needs installing first (on Linux, `curl`). The first application brings the browser, about 430 MB more, and opens it in a window: on Linux that needs a desktop.

## Commands

| Command | What it does |
|---|---|
| `aihawk [RESUME]` | Opens the app: search, score, pick and apply. Each filled form waits for your yes before it is sent (`review_minutes`). |
| `aihawk --profile FILE` | Keeps FILE as your master profile: every skill, tool, role, project and achievement you have (Markdown, text, YAML, JSON, .docx or PDF). Tailored resumes draw from it beside your CV. `m` in the app does the same. |
| `aihawk --usage` | Prints the tokens and the cost of every model call so far, by stage and by site. |
| `aihawk --record URL` | Opens the browser on a form you fill yourself, with no AI, and saves each page's fields for writing a driver. Nothing is sent. |
| `aihawk --diagnose` | Reads the log every application leaves and prints what stopped the ones not sent, the costliest cause first, with the errors behind each and where its logs are. `--days N` for more than 14 days. |
| `aihawk --run ID` | Prints one application's log step by step. `last` and `last-failed` work as an ID. |
| `aihawk --failures` | Lists the forms that were not sent in the last 30 days, by site and cause. |
| `aihawk --bench` | Scorecard per vendor: tried, sent rate, turns and tokens per form, and what is learned for each. Run it now and then: the rate should rise and the turns fall. |
| `aihawk --improve` | Ranks the week's failures by site and cause and writes a fix brief for the top 3 to `data/improve/`, for a coding agent to turn into a change. |
| `aihawk --forget SITE` | Wipes what was learned for a site or vendor (scripts, lessons, traces). |
| `aihawk-batch setup \| search \| apply \| blocked \| answer` | The same with no screen, printing JSON, for a program that applies on someone's behalf. `AIHAWK_HOME` picks the folder of each person. |

Every setting is in [Configuration](docs/configuration.md). Your CV, answers, keys and what AIHawk records stay in `~/.aihawk/` (or `AIHAWK_HOME`), never in this repository.

## Keys in the app

`?` lists every key. The ones you use most:

| Key | What it does |
|---|---|
| `space` / `Enter` | Select the job; `Ctrl+A` selects every job on the page not tried yet, again unselects them |
| `/` | Search the jobs by company, role or place |
| `f` | Filters: lowest score, application site, not tried / selected / tried, remote only, search. `x` clears them all |
| `p` | Show or hide the preview of the job beside the list (on by itself from 160 columns) |
| `i` · `o` · `t` · `a` | Read the posting · open it in the browser · tailor the resume · apply to the selected jobs |
| `e` | Settings, in groups: search, sending, browser, AI models, you, theme |
| `Ctrl+V` | Paste from your clipboard into any field (also `Shift+Insert`); a paste of several lines is joined, `Ctrl+U` clears the field |

## Guides

Written by the AIHawk team:

- [How to auto-apply to jobs](https://autoapplytools.com/how-to-auto-apply-to-jobs/): what auto-apply tools do, and what to check before you let one send applications.
- [How to apply for jobs, step by step](https://jobhuntlab.com/how-to-apply-for-jobs/): from reading a posting to following up.
- [ATS-friendly resume template](https://atsresumeguide.com/ats-resume-template/): a plain resume layout that application systems read cleanly.
- [How to write a cover letter](https://coverletterdesk.com/how-to-write-a-cover-letter/): structure, length and what to include.
- [How to keep track of job applications](https://trackyourjobsearch.com/how-to-track-job-applications/): what to log for each application, so you know what was sent and when to follow up.

---

[Sites](docs/sites.md) · [Configuration](docs/configuration.md) · [Writing a plugin](docs/plugins.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=feder-cr/Jobs_Applier_AI_Agent&type=Date&theme=dark">
  <img alt="Star history of AIHawk" src="https://api.star-history.com/svg?repos=feder-cr/Jobs_Applier_AI_Agent&type=Date" width="100%">
</picture>
