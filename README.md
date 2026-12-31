# OrderFlow - Order-to-Dispatch Automation

**Live demo: https://orderflow-automation.onrender.com** (the first page can take about 1 minute to open, because the free server goes to sleep)

**Status: Version 1 live.** All customers, orders and amounts are dummy data.

- Follows every order from entry to dispatch: credit check, stock or backorder, picking, vehicle.
- Each step has one owner and one time limit. The owner gets a reminder, and the Manager is told when a step is late.
- AI reads the notes and suggests why an order is late. A person decides. AI never moves an order.

![Order page: SO-1050 is on credit hold and 7 hours late. The page shows the note, the suggested reason and the two buttons](docs/images/order-page.webp)

| Dashboard | Process map |
|---|---|
| [![Dashboard: open and late orders, share of time by step, delay hours by role, and why orders are late](docs/images/dashboard.webp)](docs/images/dashboard.webp) | [![Process map: 8 steps in 7 lanes, one lane for each role. Each step shows its time limit](docs/images/process-map.webp)](docs/images/process-map.webp) |

The pictures are from a local copy without an AI key. That is why the order page says "Rule suggestion": fixed keywords step in when there is no AI.

## Try it in 2 minutes
1. Open the [live demo](https://orderflow-automation.onrender.com) and choose **Credit approver**.
2. Open **SO-1050**. Read the note, press **Suggest a reason**, then **Confirm**.
3. Type a reason under "Finish the step" and press **Release the order**. It moves to the stock check.
4. Open the **Dashboard**. Your decision is now counted under "Why are orders late?".

Everyone shares the same demo. If SO-1050 has already moved or its reason is already decided, press *Change role*, choose **Manager** and use *Reset demo data* on the Order board.

## Results
Tested on dummy data in December 2026. Every test and every miss is in [docs/test_results.md](docs/test_results.md).

| Test | Result |
|---|---|
| 17 points of the test list, such as "Rs 1 over the credit limit goes on hold" | 17 of 17 passed |
| Problems planted in the dummy data that can be seen in the app | 33 of 33, and 0 false alarms on the other 27 orders |
| The same problems, found by the time limit alone | 26 of 33. The other 7 were not late and show only as a credit hold or backorder |
| Delay reason from 40 test notes, Gemini | 34 of 40 (2 wrong, 4 without an answer because Gemini was busy) |
| Delay reason from 40 test notes, fixed keywords | 23 of 40 |

On the live site, checked by hand: Gemini suggested "Payment overdue" for SO-1050, a note that tried to trick the AI did not move the order, and the keywords stepped in once when Gemini did not answer.

## Limits
- **Dummy data only.** The orders and their problems are made up for this demo, so finding them is easier than in real life.
- **No logins.** Anyone can choose any role and change the demo.
- **No result from a real business.** No company has used it, and there is no real data from before to compare with.
- The time limits are examples. They are in a database table, and there is no page to change them yet.
- For picking, vehicle, order errors and customer requests the app only knows which step is slow. The reason has to be in a note.
- The current SOPs have not been tested with a person. [One friend tested the first version](docs/sop_friend_test.md), and it was changed after that.
- Not tested on a real phone, in Firefox or in Safari.

## Next steps
- Logins, so that each person has only their own role
- Read orders from an ERP instead of dummy data
- Send reminders by email. Now they are only inside the app
- A page for the Manager to change the time limits
- Part shipments

## Why I built this
During an internship I studied order delays and found that more time was spent inside the company than in transport. The internal time was not split by step, so it was hard to say which step was slow or who owned the delay. I recommended tracking each step separately. This project builds that idea as a working app.

A typical manual process, assumed for this demo:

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

The process map at the top shows the new process.

## What version 1 has
- [x] Order board showing the current step, owner and time left
- [x] Rules for credit check, stock check and backorder
- [x] Time limit for each step, with a reminder and then escalation
- [x] AI agent that suggests a delay reason from the notes
- [x] Confirm or correct for every AI suggestion, saved in the history
- [x] Dashboard: average time by step, late orders, top delay reasons
- [x] User guide and SOP for each role

## How the rules work
- **Order entry:** an order needs a customer, at least one item and a promised date before it can move.
- **Credit check:** hold if outstanding + the customer's other open orders that passed credit + this order is more than the credit limit, or if the oldest bill is more than 15 days overdue.
- **Stock check:** available = on hand minus reserved. Every item is reserved, or the whole order goes to backorder.
- **Backorder:** Planning sets a date, enters what arrived, and the stock rule runs again.
- **Dispatch:** stock goes down and the order value is added to the customer's outstanding amount.
- **Time limits:** only working hours count, Monday to Saturday, 9:30 to 18:30. At 75% of the limit the owner gets one reminder. At 100% the Manager is told once. At 200% the order is shown in red at the top of the board.
- **Start:** the first page asks "Who are you today?" and shows how much work waits for each role. After that the role stands at the top of every page. It turns green when it was changed. *Only look around* opens everything without buttons to change an order.
- **My work:** the open steps of the chosen role, most urgent first. The Manager sees every late order. When a step is finished, its messages are no longer shown there.
- **When the time is checked:** each time the board or My work opens, and by GitHub Actions 4 times a day from Monday to Saturday. The database marks a step only once, so a second check sends nothing. If the check fails, the pages still open and say so.
- **Delay reason:** the owner of the step or the Manager asks for a suggestion. Gemini reads the notes, the step and the hours late. No order number, customer or amount is added. The reason must be on a fixed list and its evidence must be words from a note, otherwise it is rejected or marked unclear. The suggestion is "pending" and counts in no report until a person confirms or changes it.
- **Email updates:** delay emails are caught by Power Automate and pasted into this page by a person. They are not connected automatically.
- **Without AI:** if there is no key, an error, or more than 30 calls in an hour, fixed keywords are used and the page says "Rule suggestion".
- **Sample reasons:** the 24 finished dummy orders with a planted problem start with that reason already decided, so the dashboard is not empty after a reset. They are marked "Sample data" on the order page and the dashboard. No person and no AI decided them, and they never count in the AI agreement.
- **Process and SOP:** the page shows the process before and after as swimlanes. Each of the 7 roles has an SOP that prints on one A4 page, with a picture of the real order page and numbers that show where to click. `python scripts/sop_pictures.py` makes the pictures again from dummy data. It needs Chrome or Edge. Owners and time limits on it are read from the same table the app uses.
- **Cancel:** Sales or the Manager, with a reason, at any step before dispatch. Reserved stock is released.
- **Roles:** only the owner of a step or the Manager can act.
- **Double click:** each button works once, for one visit to one step.
- **History:** every move saves who did it, when, from which step to which, and why.
- **Demo data:** the 60 orders go back to the start on the first visit of each new day (India time). The Manager can also do it with *Reset demo data*. If two people ask at the same moment, it happens once.

### Dashboard numbers
The dashboard shows roles, not people, because the aim is to fix steps.

| Number | How it is counted |
|---|---|
| Open orders | Not dispatched or cancelled |
| Late now | Open orders whose current step has reached its time limit, as on the board |
| On-time dispatch | Dispatched on the promised date or before / all dispatched |
| AI agreement | AI suggestions confirmed unchanged / all AI suggestions a person reviewed. Rule suggestions and sample reasons are left out |
| Average time per step | Working hours of completed steps only. A step that ended because the order was cancelled is not completed |
| Where does the time go? | Hours in the step / hours in all steps, with open steps until now |
| Who has the most delay? | Working hours past the time limit, added up, with open steps until now |
| Why are orders late? | Decided reasons only, never pending ones |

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

Both free plans go to sleep after a quiet time. `/health` does not use the database, so Neon can sleep.

## Author
**Anshul Silhare** - PGDM Research & Business Analytics, WeSchool Mumbai

[LinkedIn](https://www.linkedin.com/in/anshul-silhare) | [GitHub](https://github.com/AnshulSilhare)
