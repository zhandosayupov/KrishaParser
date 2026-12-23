# KrishaParser

[![tests](https://github.com/zhandosayupov/KrishaParser/actions/workflows/tests.yml/badge.svg)](https://github.com/zhandosayupov/KrishaParser/actions/workflows/tests.yml)

Finds apartments in Almaty that are listed on [krisha.kz](https://krisha.kz) for less than
comparable ones, and builds a report you can filter and sort: a single `report.html` file
that opens in any browser.

Ordinary code collects the listings and does the maths. AI does only what code can't: it looks
at the photos, rates the condition of the apartment, and checks the seller's claims about
renovation, furniture and appliances.

It runs locally as plain Python and SQLite, with no server. The console output, the report and
the code comments are in Russian.

## How it works

| Step | Command | What it does |
|---|---|---|
| Collect | `run.py collect` | Reads the search result pages into a local database; tracks price changes and listings that were taken down |
| Calculate | `run.py enrich` | Merges duplicate listings, finds comparable apartments, estimates the benefit |
| Photos | `run.py photos` | Downloads listing photos |
| Photo rating | `run.py vision` | AI rates the finish from 1 to 10, notes furniture and appliances, flags where the text and photos disagree |
| Verdict | `run.py analyst` | AI gives the best candidates a verdict: worth a visit, doubtful or skip |
| Report | `run.py report` | Builds `report.html` |

`run.py` with no arguments runs collect, calculate and report. The photo and AI steps are
separate because they take longer and use up your AI limit.

### How the benefit is estimated

Comparing price per m² alone favours apartments that need a full renovation. So the tool also
works out a **move-in-ready price**: the asking price, plus materials to bring the apartment to
a good condition, minus the value of furniture and appliances that stay.

That price is compared with the median of three groups:

- the same residential complex;
- the surroundings: same district, building type and construction period, similar area;
- the whole district, similar area.

By default the most cautious of the three results is used. Groups with too few apartments are
ignored, and missing data stays empty instead of being guessed.

## Installation

You need Python 3.10 or newer. The commands below are for Windows; on Linux and macOS use
`.venv/bin/python` instead of `.venv\Scripts\python`.

```
git clone https://github.com/zhandosayupov/KrishaParser.git
cd KrishaParser
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Usage

A first run, trying the slower steps on a few apartments:

```
.venv\Scripts\python run.py              # collect + calculate + report
.venv\Scripts\python run.py photos 20    # photos for 20 apartments
.venv\Scripts\python run.py vision 5     # AI photo rating for 5 apartments
.venv\Scripts\python run.py analyst 2    # AI verdicts, up to 2 per scenario
.venv\Scripts\python run.py report       # rebuild the report with the AI results
```

Leave out the number to process everything. The two scenarios are apartments to renovate and
apartments ready to live in.

Other commands:

```
.venv\Scripts\python run.py stats        # database summary
.venv\Scripts\python run.py compare      # compare AI models on the same apartments
```

You can interrupt the photo and AI steps at any time: the next run continues where they stopped.
An interrupted `collect` keeps what it has saved but starts again from the first page. Logs are
written to `data/logs/`.

## Configuration

Everything is in `config.yaml`:

- **`search_url`**: a krisha.kz link. Draw an area on the site's map and paste the whole
  address. Only the city and the area borders are taken from it.
- **`filters`**: price, rooms, area, year, floor and so on. Filters inside the link are ignored.
- **`collector`**, **`photos`**: pauses and limits.
- **`llm`**: which AI service and model to use for each step.
- **`benefit`**: the cost of renovation, furniture and appliances. These are rough estimates for
  Almaty, so adjust them to your own view of the market.
- **`comps`**, **`buckets`**: how comparable apartments are chosen and how the report groups them.
- **`compare`**: the models tested by `run.py compare`.

To keep several searches side by side, give each one its own settings file with its own database
and report:

```
.venv\Scripts\python run.py all --config configs/golden_square.yaml
```

## Connecting an AI

There are two options, set per step in `config.yaml`:

- **`claude_cli`** (default): uses a Claude subscription, no API key needed. Install Claude Code
  and sign in once with `claude auth login`.
- **`openai_compatible`**: any service with an OpenAI-compatible API, such as Gemini, Mistral,
  Groq, OpenRouter or a local Ollama. Set the address, the model and the name of the environment
  variable that holds the key.

To add another provider, write one function in `krisha/llm.py`.

## Project structure

| File | Purpose |
|---|---|
| `config.yaml`, `configs/` | Settings |
| `run.py` | Entry point and commands |
| `krisha/config.py` | Reads the settings and builds the search address |
| `krisha/collector.py`, `parse.py` | Collect and parse search result pages |
| `krisha/db.py` | SQLite tables |
| `krisha/enrich.py` | Duplicates, "urgent" and "open to offers" marks |
| `krisha/benefit.py` | Comparable apartments and the benefit estimate |
| `krisha/photos.py` | Photo download |
| `krisha/llm.py` | The single place that talks to AI services |
| `krisha/vision.py` | Photo rating and the check against the text |
| `krisha/analyst.py` | Verdicts on the best candidates |
| `krisha/compare.py` | Comparison of AI models |
| `krisha/report.py`, `report_template.html` | The report |
| `tests/` | Tests that run offline on saved pages |
| `CLAUDE.md`, `AGENTS.md` | Project rules for AI assistants (in Russian) |
| `data/` | Database, photos and logs; created locally, not in the repository |

## Tests

```
.venv\Scripts\python -m unittest discover tests
```

The tests never contact krisha.kz or any AI service.

## Limitations

- Individual listing pages are protected by a bot check, and this project does not bypass it.
  So there are no coordinates, and descriptions are cut to about 300 characters.
- Prices are what sellers ask, not what apartments actually sold for.
- Duplicates are matched by a rule of thumb: same building, rooms, area and floor, with prices
  within 7%. Some will be missed.
- The AI can misjudge photos. Treat the report as a shortlist of what to check, not as advice to buy.
- This is a tool for personal use. Follow the krisha.kz rules and don't increase the request rate.
