# OrderFlow - Order-to-Dispatch Automation

**Tracks every order through credit check, stock or backorder, picking and dispatch, so each delay has a clear reason and a clear owner.**

> **Status: in development (started December 2026).** The design below is ready. Features are ticked off as they are built and tested. All customers, orders and amounts are dummy data.

## Why I am building this
During an internship I studied order delays and found that more time was spent inside the company than in transport. The internal time was not split by step, so it was hard to say which step was slow or who owned the delay. I recommended tracking each step separately. This project builds that idea as a working app, using dummy data only.

## Before: delays are visible, reasons are not
Typical manual process, assumed for this demo:

```mermaid
flowchart LR
  subgraph Sales
    A[Order entered in ERP]
  end
  subgraph Accounts
    B[Credit check by call or email]
  end
  subgraph Warehouse
    C[Stock checked by hand]
    D[Pick and pack]
  end
  subgraph Transport
    E[Load and dispatch]
  end
  A --> B --> C --> D --> E
```

## After: every step has an owner and a time limit
```mermaid
flowchart TB
  subgraph Sales
    A[Order entered]
  end
  subgraph Accounts
    B{Credit OK?}
  end
  subgraph Approver[Credit approver]
    B1[Credit hold: release or reject]
  end
  subgraph Warehouse
    C{In stock?} -- Yes --> P[Pick the order]
  end
  subgraph Planning
    C1[Backorder: set date] --> C2[Backorder: wait for stock]
    C2 -- Still short --> C1
  end
  subgraph Transport
    D[Stage, load and dispatch]
  end
  A --> B
  B -- Yes --> C
  B -- No --> B1
  B1 -- Release --> C
  B1 -- Reject --> X[Cancelled]
  C -- No --> C1
  C2 -- Enough --> P
  P --> D
```

If any step runs past its time limit:

```mermaid
flowchart LR
  F[Reminder to the step owner, then escalation to the manager] --> G[AI reads notes and suggests a reason] --> H[Person confirms or corrects] --> I[Delay report by step and owner]
```

## Version 1 scope
- [x] Order board showing the current step, owner and time left
- [x] Rules for credit check, stock check and backorder
- [x] Time limit for each step, with a reminder and then escalation
- [x] AI agent that reads order notes and suggests a delay reason
- [x] A person confirms or corrects every AI suggestion, and the change is logged
- [x] Dashboard: average time by step, late orders, top delay reasons
- [ ] User guide and SOP for each role

## Design rules
1. Rules decide the flow. AI only reads notes and suggests a reason.
2. An AI suggestion stays "pending" and counts in no report until a person confirms or changes it.
3. Every status change records who did it and when.

## How the rules work
- **Order entry:** an order needs a customer, at least one item and a promised date before it can move.
- **Credit check:** hold if outstanding + the customer's other open orders that passed credit + this order is more than the credit limit, or if the oldest bill is more than 15 days overdue.
- **Stock check:** available = on hand minus reserved. Every item is reserved, or the whole order goes to backorder.
- **Backorder:** Planning sets a date, enters what arrived, and the stock rule runs again.
- **Dispatch:** stock goes down and the order value is added to the customer's outstanding amount.
- **Time limits:** only working hours count, Monday to Saturday, 9:30 to 18:30. At 75% of the limit the owner gets one reminder. At 100% the Manager is told once. At 200% the order is shown in red at the top of the board. Messages are inside the app, there are no emails.
- **Start:** the first page asks "Who are you today?" and shows how much work waits for each role. After that the role stands at the top of every page. It turns green when it was changed. *Only look around* opens everything without buttons to change an order.
- **My work:** the open steps of the chosen role, most urgent first. The Manager sees every late order. When a step is finished, its messages are no longer shown there.
- **When the time is checked:** each time the board or My work opens, and by GitHub Actions 4 times a day from Monday to Saturday. The database marks a step only once, so a second check sends nothing. If the check fails, the pages still open and say so.
- **Delay reason:** the owner of the step or the Manager asks for a suggestion. Gemini reads the notes, the step and the hours late. No order number, customer or amount is added. The reason must be on a fixed list and its evidence must be words from a note, otherwise it is rejected or marked unclear. The suggestion is "pending" until a person confirms or changes it. It never moves an order.
- **Without AI:** if there is no key, an error, or more than 30 calls in an hour, fixed keywords are used and the page says "Rule suggestion".
- **Sample reasons:** the 24 finished dummy orders with a planted problem start with that reason already decided, so the dashboard is not empty after a reset. They are marked "Sample data" on the order page and the dashboard. No person and no AI decided them, and they never count in the AI agreement.
- **Dashboard:** see the table below. It shows roles, not people, and gives the count beside every average and percentage.
- **Process and SOP:** the page shows the process before and after as swimlanes. Each of the 7 roles has an SOP that prints on one A4 page, with a picture of the real order page and numbers that show where to click. `python scripts/sop_pictures.py` makes the pictures again from dummy data. It needs Chrome or Edge. Owners and time limits on it are read from the same table the app uses. The "before" map is an example, not taken from a company.
- **Cancel:** Sales or the Manager, with a reason, at any step before dispatch. Reserved stock is released.
- **Roles:** only the owner of a step or the Manager can act. Anyone can pick a role in this demo, a real version needs logins.
- **Double click:** each button works once, for one visit to one step.
- **Demo data:** the 60 orders go back to the start on the first visit of each new day (India time). The Manager can also do it with *Reset demo data*. If two people ask at the same moment, it happens once.

### Dashboard numbers
| Number | How it is counted |
|---|---|
| Open orders | Not dispatched or cancelled |
| Late now | Open orders whose current step has reached its time limit, as on the board |
| On-time dispatch | Dispatched on the promised date or before / all dispatched |
| AI agreement | AI suggestions confirmed unchanged / all AI suggestions a person reviewed. Rule suggestions and sample reasons are left out |
| Average time per step | Working hours of completed steps only. A step that ended because the order was cancelled is not completed |
| Share of time by step | Hours in the step / hours in all steps, with open steps until now |
| Delay hours by owner role | Working hours past the time limit, added up, with open steps until now |
| Top delay reasons | Decided reasons only, never pending ones |

There is no "time saved", because there is no real data from before. All of this is dummy data, not a business result.

## Stack
Python, FastAPI, PostgreSQL on Neon (SQLite on your own computer), hosted on Render. Gemini API for the delay reason.

## Run it on your computer
Needs Python 3.11 or newer.

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app
```

Open http://127.0.0.1:8000. The first start fills a local database with 60 dummy orders. The clock keeps running, so more orders become late with time. To set the data back to today, choose the Manager role and use *Reset demo data*, or run `python -m data.seed`.

To run the checks, run `python -m pytest`. They use SQLite. To use Postgres, set `TEST_DATABASE_URL` to an empty test server first, never to the real database. GitHub Actions runs all checks on both SQLite and Postgres 16 after every push.

## Put it online
1. **Neon:** create a Postgres database and copy its connection string.
2. **Render:** create a web service from this repository.
   - Build command: `pip install -r requirements.txt`
   - Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
   - Health check path: `/health`
   - Environment: `DATABASE_URL`, with the connection string from Neon. Type it in Render only, never in a file.
3. **Timed check:** make up a long random text and type it in two places, never in a file:
   - Render: environment variable `JOB_TOKEN`
   - GitHub: Settings, Secrets and variables, Actions, new repository secret `JOB_TOKEN`

   To try it, open Actions, *Time limit check*, *Run workflow*. GitHub starts timed jobs only from `main`, sometimes some minutes late, and stops them after 60 days without a change in the repository.

The first start makes the tables and the dummy data. `.python-version` tells Render to use Python 3.13. For AI suggestions, type `GEMINI_API_KEY` and `GEMINI_MODEL` in Render too. On the free plan Google may use the text to improve its products, so use dummy data only.

Both free plans go to sleep, so the first page after a quiet time is slow. `/health` does not use the database, so Neon can sleep.

## How it will be tested
Dummy orders with known delays and known reasons. Results to be reported here: late orders caught, correct AI suggestions, and end-to-end test cases passed.

### Delay reasons, 40 test notes
The notes in `tests/orderflow_notes.csv` were made with AI help, and I checked every label. They are only for this test and are not in the prompt or the keywords, which were written first.

| Method | Right |
|---|---|
| Fixed keywords | 23 of 40 |
| Gemini (`gemini-3.5-flash-lite`) | 34 of 40 |

One run on 26 December 2026. Of the 6 that were not right, 2 were wrong answers and 4 got no answer because Gemini was busy (error 503). In the app the keywords step in when that happens. These are made-up notes, so this is not a business result.

To repeat it: `python tests/check_notes.py`. The AI part needs `GEMINI_API_KEY` and `GEMINI_MODEL`.

### SOP, 3 tasks for a person who does not know the app
The tasks are in `docs/sop_friend_test.md`. One friend did them by following the first version of the SOPs. The feedback, and what was changed on the order page and in the SOPs after it, is in the same file. The new version has not been tested with a person yet.

## Author
**Anshul Silhare** - PGDM Research & Business Analytics, WeSchool Mumbai

[LinkedIn](https://www.linkedin.com/in/anshul-silhare) | [GitHub](https://github.com/AnshulSilhare)
