# The Council: a trader that judges and improves itself

This guide is for anyone who runs, checks or changes the council. No trading background is needed. Special words are explained at the end.

## What it is

The council is a trading engine that looks for days on which a market really goes somewhere. It decides every half hour, closes everything before the day ends, writes a review of its own work every evening, and changes itself in small steps that were tested first.

It works in two modes:

| Mode | What it does | Allowed now |
|------|--------------|-------------|
| `watch` | Trades on paper with live OANDA prices. It has no code path to an order. | Yes |
| `practice` | Trades the OANDA practice account through the project's own risk checks. | No, see "From paper to the practice account" |

There is no mode for real money.

## What we know and what we do not know

**Nobody can promise that this makes money.** Here is the full record, good and bad.

1. **The first design failed its test.** Design 1.0 was chosen on prices up to the end of 2023. Then it was run once on 2024 to 2026, years it had never seen. It lost 3.37%, with a Sharpe of minus 0.26.
2. **The cause was found.** Design 1.0 made trades bigger or smaller depending on the kind of day. That had looked very good on the old years. On the new ones it turned a year of plus 17% into plus 0.5%.
3. **Design 2.0 leaves that part out.** Nothing was added. Because this choice was made after seeing every year, no old price can prove design 2.0. Only new days can. That is what watch mode is for.

This is design 2.0 on past prices, after costs and inside every risk limit, as the council worked it out on the evening of December 31, 2026:

| Year | Result | Year | Result | Year | Result |
|------|--------|------|--------|------|--------|
| 2012 | +15.5% | 2017 | +4.1% | 2022 | +3.4% |
| 2013 | +12.7% | 2018 | +19.7% | 2023 | +8.0% |
| 2014 | +4.8% | 2019 | +0.3% | 2024 | +17.5% |
| 2015 | minus 3.0% | 2020 | +8.6% | 2025 | minus 3.2% |
| 2016 | +0.2% | 2021 | +9.4% | 2026 | minus 1.4% |

That is about 6% a year on average, with a Sharpe a little above 0.9 and a worst fall of about 8%.

Read this table with four warnings in mind:

* **The last two years lost money, 2.2% a year.** If nothing had changed, two years no better than these would come up only about 2 times in 100. That is hardly bad luck, so the edge is probably fading. The rule was published in 2024, and when many people use a rule, it often stops working. The council notices that, but slowly, see "It lets go slowly" below. It cannot create an edge that is no longer there.
* **Most of the profit came from a few strong years.** If the future is like a random mix of the past, one year ahead lands between minus 4% and plus 19% nine times out of ten, and about one year in six loses money.
* **A single year is a rough number.** The council measures its costs again every evening. A slightly different cost can push a vote just above or below one half, and then a whole trade appears or disappears. In 49 replays with costs up to 4% lower or higher, the year 2025 came out between minus 3.5% and minus 0.8%, mostly close to minus 3.2%. The answer about bad luck moved between 1 and 4 times in 100. With costs 50% higher the average falls to about 4% a year, and with doubled costs to about 3%.
* **If there is an edge, it is in stock indices.** The same rule lost money after costs in every currency pair that was tested.

### Ideas that were tested first

All on prices up to 2023, after costs. The number is the Sharpe, where zero means nothing was earned.

| Idea | Result |
|------|--------|
| Following trends and breakouts in currencies, over days to a year | minus 0.8 to +0.2, and worse when flat over weekends |
| Holding currencies that pay more interest | minus 0.2 to minus 0.1 |
| Buying cheap currencies, measured over five years | minus 0.1 to +0.1 |
| Trading against moves of one to five days in currencies | minus 1.5 to minus 0.4 |
| Trading against stretched moves inside the day | below zero on average in every market |
| Fixed hours of the day, weekend gaps, and month end flows in currencies | gone in the second half of the years, or smaller than the costs |
| Breakouts inside the day in currencies | minus 0.6 to minus 4 |
| Breakouts inside the day in the S&P 500 and Nasdaq 100 | about 0.65 on average, above zero in all 72 versions |
| Buying US indices after a weak close | 0.66, then only 0.21 on 2024 to 2026, so it is the first apprentice |

### The search for a second idea

On January 1, 2027 nine more ideas were on the list. This time the rules came first, in writing:

* Every idea needs a reason why somebody pays for it.
* The average over all its versions counts, not the best version. It has to reach 0.5 on the years up to 2023.
* Only an idea that passes gets an exam on 2024 to 2026, and it gets that exam once.

| Idea | Who would pay for it | Average up to 2023 | Exam |
|------|----------------------|------------|------|
| Trading against the crowd of OANDA's customers | Most private traders lose | minus 0.55 | none |
| Following price toward clusters of waiting stop orders | Traders who are forced out | not tested, because of its huge download and the weak result above | none |
| Buying stock indices at the turn of the month | Nobody in particular, wages are invested then | 0.34, and only about 0.1 in the second half of the years | none |
| Trends in oil, metals and grains | Producers who protect their price | 0.0, and minus 0.75 when flat over weekends | none |
| Close relatives that drift apart, such as two oil prices | Large orders that push one of them | 0.11 before costs, minus 1.71 after | none |
| Stock indices on the day before a Fed decision | Those who fear the news | no different from luck | none |
| Stock indices around the day on which options end | Dealers who undo their hedges | minus 0.05 | none |
| Dollars against yen in the morning of Japanese payment days | Importers who need dollars before 9:55 | 0.78 | **failed**, minus 0.52 |
| Stock indices against the month, in its last days | Funds that keep fixed shares of stocks and bonds | 0.62 | passed, 0.43 |

The Japanese payment days show why the exam is needed. That idea looked better than every other one in these two tables, and then it lost money in the very years in which somebody would have started to trade it.

Only the last one is left. It is the second apprentice. `python council.py apprentice` recalculates the version that is at work, with real trading hours and with yields only from the moment they are published: 0.80 up to 2023 and 0.50 since then. Do not expect much from it, for five reasons:

* **It is small.** At its stake on paper it earned about 1.0% a year up to 2023 and 0.4% a year since then. Its worst fall was 2.0%.
* **Three years of exam prove little.** An idea without any value would pass this exam about one time in three.
* **Much of the profit came from a few stormy months**, in 2011, 2015 and December 2018.
* **Since 2017 most of it came from Mondays**, and no reason for that was found.
* **It was published in 2025.** When many people use an idea, it often stops working.

Its costs are the spread and OANDA's markup for holding overnight. Interest and dividends are left out. With them the two numbers would be 0.79 and 0.53.

The exam was calculated twice, and this is why. The first calculation bought European indices on Sunday evening at Friday's closing price, which nobody could have done. The repaired one used the same rule and the same pass mark of 0.24. The exam moved from 0.41 to 0.43, and the chosen version up to 2023 from 0.81 to 0.77. A test now guards against that mistake.

## How it works

### The rule

The rule comes from a paper by Zarattini, Aziz and Barbon (2024). Most of the time a price wanders inside a normal range around the day's opening price. A move beyond that range tends to go on until the close. So the council buys when price breaks out above the range, sells when it breaks out below, leaves when the move fades, and is always out before the session ends.

### Who does what

| Part | Its job |
|------|---------|
| **Seats** | 72 versions of the rule. They differ in what counts as normal, how far is far enough, and when a move is over. |
| **Votes** | Every seat votes to buy, sell or stay out. A trade needs at least half of all votes, after subtracting the votes for the other side. It ends when less than a quarter is left. |
| **Inventor** | Breeds new seats from the best ones every 63 trading days. |
| **Desk** | Decides how much each market may risk. It doubts every good record, because a good record can be luck. |
| **Critic** | Compares each trade with the replay every evening, explains losses, asks whether the edge is still alive, and can lower risk or stop new trades. |
| **Apprentices** | Two different ideas that work on paper, without pay, until their live record is convincing. |

### The apprentices

* **The first one** buys a US stock index when it closes near the low of its day, and sells it after a strong close. It watches every close, so it misses a trade when the computer is off.
* **The second one** bets against the month in its last days. Pension funds and mixed funds keep fixed shares of stocks and bonds. When stocks did better than bonds during a month, these funds have to sell stocks at its end. When stocks did worse, they have to buy. The apprentice goes ahead of them in eight US and European stock indices. On each of the last six trading days of a month it looks once, half an hour before the close in New York. At the last look it is out, and it holds nothing over a weekend. It does its work in the evening from stored prices, so a computer that was off changes nothing.

The review says every evening how both are doing. The judge needs 60 trading days before it says anything, and that takes the second one about a year. Only a person can give an apprentice money.

### A day at work, in UTC

1. **21:40, the evening before.** It downloads new prices, learns from the finished day, lets the second apprentice do its work, writes its review and makes the plan for the next trading day. This takes a few minutes.
2. **Every half hour while a market is open.** It counts the votes and decides: buy, sell, hold, leave or wait. Every decision goes into the journal with its reason, also the decision to do nothing.
3. **Before every entry.** It checks the limits, the spread, the age of the price and how far price has moved since the half hour. If something is wrong it stays out and writes down why.
4. **All the time.** Looking after open trades comes first, before learning and before new trades. Every trade has a protective stop from the first second.
5. **At the end of the session.** Everything is closed. The council holds nothing overnight. On Fridays no trade starts from 16:00 on, and everything is closed by 20:00. Only the apprentices may hold for longer, on paper.

It stays out on days with short hours, such as the day after Thanksgiving.

## How it improves itself

| What changes | How often | How | What keeps it honest |
|--------------|-----------|-----|----------------------|
| Votes of the seats | Every evening | Seats that earned gain votes, seats that lost fade | No seat drops to zero, so an old version can come back when the market changes |
| New seats | Every 63 trading days | 60 children are tried on the past and the best 6 join | What a seat did before its birth counts for nothing. All inventions together get at most a quarter of the votes. |
| Trust in each market | Every evening | Its record so far, older days counting less | Four imaginary ordinary years are added to every record, so luck is not enough |
| Normal range and stop | Every day | The size of recent days | A wilder market gets a wider stop and a smaller position |
| Markets that move together | Every evening | Measured over about a year | The same bet is not paid for twice |
| Assumed costs | Every evening | The spread of the last five months or three weeks, whichever is larger | Costs are never taken from a good week |
| Brake | Every evening | Real trades against the same trades in the replay | It can halve the size or stop new trades. It can never raise risk. |

### It lets go slowly

In the replay the desk moved its trust like this:

| Market | From | To |
|--------|------|----|
| S&P 500 | 100% in January 2025 | 21% in December 2026, after a losing year |
| US crude oil | 74% in January 2020 | 0% in January 2023 |
| Nasdaq 100 | 23% in January 2018 | 100% in July 2021, after four earning years in a row |

So it does follow the market, but over years and not over weeks. If an edge disappears, trust in that market falls to half after about five years. If the market even loses its costs, it takes about three. This is on purpose. Two years of results say little: a good idea can have two bad years by bad luck, and a worthless idea looks good after two years about half of the time. A council that reacts faster would mostly run after luck.

Three things guard the time in between:

* The review asks every evening whether the edge is still alive. It compares the last two years with all the years before.
* New trades stop when the account is 10% below its highest value.
* A person decides whether the design goes on. The question about the edge only warns, because nobody has shown that braking on it would help.

### What it may never do by itself

* Raise a risk limit. The limits live outside the council, and the trade orchestrator checks every order again.
* Change a number in `config/council.json`.
* Send orders to the practice account without approval, or touch real money at all.
* Pay an apprentice, or add a market.

## The app

**Double click `AegisFX.cmd` in the project folder.** A black window opens, and then the app. In a terminal, `python council.py app` does the same. The app also opens in any browser on this computer at http://127.0.0.1:8600/. No other computer can reach it.

For a shortcut on the desktop, right click the file and choose "Show more options", "Send to", "Desktop". A matching icon is `dashboard/live/AegisFX.ico`.

On a new computer three things have to be done once:

1. Install Python 3.11, and tick "Add Python to PATH" while doing so.
2. In the project folder run `python -m pip install numpy==1.24.3 pandas==1.5.3 python-dotenv==1.0.0 tzdata==2025.2`. These are the versions it was tested with.
3. Put the practice keys into `.env` as `OANDA_DEMO_API_KEY` and `OANDA_ACCOUNT_ID`.

The first start downloads prices since 2010 and takes several minutes. The app shows how far it is.

Keep the black window open, because it is the engine room. Closing it stops the app and the council that works on paper. Closing the app's own window stops nothing. Double click the file again to bring it back.

| Page | The questions it answers |
|------|--------------------------|
| **Today** | What does the council expect right now? What has it done today? How is the money doing? A line below the headline warns while the council's own check says that its rules got worse. |
| **Trades** | Which trades did it make, how did they end, and why? Every trade leads to its map. The apprentices have their own lists below. |
| **Diary** | What does the council think of its own work? This is the review it writes every evening. |
| **Track record** | Is the live result normal for this design? How did it do on past prices? How are the apprentices doing? What is missing before it may use the practice account? |

What the app does by itself:

* It starts the council in watch mode when none is at work, and starts it again when it stops. It leaves a council alone that somebody else started, and it never starts practice mode.
* It keeps the computer awake while it is plugged in. On battery, or with the lid closed, the computer can still fall asleep. Then nobody looks after the trades.
* It only reads. It has no way to place an order or to change a decision.

### How to read the map

The large picture on the first page is a map of one market on one day.

* **The line with the dots** is the price. Every dot is a vote, one each half hour. It is coloured while the council holds a trade.
* **Every thin line** is the price at which one member votes. The more lines the price has crossed, the more votes there are, and the deeper the colour of the land becomes.
* **The blue river** is the usual range. Nobody votes there.
* **Above the green line** half of all votes are for buying, so the council buys. **Below the purple line** it sells.
* **The bar at the next half hour** shows what the next vote brings at which price.

Beside the map sits the council itself. Every circle is one member, and a larger circle has more votes. Diamonds are members the council invented. Those who vote to sell sit on the left, those who vote to buy on the right. Point at a member to see its rule and its two lines on the map. Point at the map to look back at an earlier vote, or press "Play the day".

## Running it from a terminal

Work from the project folder.

| Command | What it does |
|---------|--------------|
| `python council.py app` | Opens the app and keeps the council at work on paper |
| `python council.py watch` | Starts the council on paper without the app. Stop it with Ctrl and C. |
| `python council.py status` | What it believes, plans and holds now |
| `python council.py review` | Its latest evening review |
| `python council.py replay` | The design on past prices, year by year |
| `python council.py apprentice` | The second apprentice's idea on past prices, year by year |
| `python council.py approve` | Records your approval for the practice account |
| `python council.py practice` | Trades the practice account. Refuses until everything required is in place. |

Only one council can run at a time. A second one refuses to start.

**The computer must stay on and awake.** The council does not run in the cloud. When it stops, it can be started again at any moment. It rebuilds what it knows from prices and reaches the same decisions as if it had never stopped.

### Once a day

1. Open the app. The top of the page should say "At work on paper".
2. Read the newest page of the diary. Look at "Did I trade the way I was tested?" first, then at "Is my edge still alive?".
3. If you see a problem, look it up here:

| Message | Meaning | What to do |
|---------|---------|------------|
| The app is not running any more | The black window was closed, or the computer was restarted | Double click `AegisFX.cmd`. The page goes on by itself. |
| The council is not at work | It stopped, and the app is about to start it again | Wait a minute. If it keeps stopping, read the end of `logs/council_watch.log`. |
| The council is learning | It works through the latest prices, after every start and every evening | Wait a few minutes |
| There are no live prices | OANDA does not answer | Check the internet. The app keeps asking. |
| Another program uses port 8600 | The app cannot open its address | Close the other program, or restart the computer |
| A look failed, 10 in a row | No connection, or OANDA is down | Check the internet. It keeps trying by itself. |
| OANDA answered 401 | The API key is no longer valid | Create a new practice key at OANDA and save it in `.env` |
| No answer for one market | Prices for this market are missing | Nothing. The other markets go on. |
| The month end apprentice failed: the bond yields could not be read | FRED, the public source of this one number, does not answer | Nothing. The council works on, and the next evening catches up. |
| Could not close yet, will keep trying | OANDA refused the close or did not answer | If it lasts more than a few minutes, close the trade in the OANDA portal |
| Trouble with an order: it had been filled and was closed | The connection dropped while an order was sent | Nothing. If it happens often, check the internet connection. |
| The critic is braking | Real trades do worse than the same trades in the replay. Something is broken, or real costs are higher than assumed. | Find the cause first. Do not restart it in the hope that it goes away. |
| The broker shows a trade the council did not open | Somebody or something else trades on this account | Close that trade. Until then the council opens nothing. |
| The account is 10% below its highest value | The approved maximum loss | No new trades. A person decides what happens next. |
| They may have stopped working | On past prices the last two years of these rules were weak | Read the yellow box on the page "Track record" |
| Two weak years are "hardly bad luck" | The edge has probably gone | Decide whether this design goes on. Do not change numbers to make the message go away. |

## From paper to the practice account

`python council.py practice` refuses to start until all of this is true:

1. `directives/council_engine.md` exists and names the design version. A draft is in `docs/council_engine_directive_draft.md`. It becomes a directive only when it is approved.
2. The operator ran `python council.py approve` and typed the sentence it asks for.
3. It completed at least five full days in watch mode, each with its review. A day is full when the council followed a market it may trade from the open to the close. Holidays and days of another design do not count.
4. The paper record is clean: trades on paper match the replay.

Five days show that it works as built. They do not show that it makes money. That takes at least a year, and in the replay even this design lost money in three of fifteen years.

## Changing it

* **The code:** change it, add a test and run all tests.
* **The design:** a changed number in `config/council.json` makes a new design. Raise `design_version`. Approval and watch days start again. A test fails when a number changes and the version does not.
* **A new idea:** never add it to the council directly. Let it work as an apprentice first. An idea that looks good on old prices has proven nothing, as design 1.0 showed.
* **The years 2024 to 2026 are used up.** They were looked at while choosing design 2.0 and the first apprentice, and they were the exam in the search for the second one. Do not use them as a test again.

## Testing it

All tests, one command, no network and no broker:

    python -m pytest tests -q

That takes about four minutes. The tests need a few more packages, once: `python -m pip install pytest==8.4.2 streamlit==1.49.1 pyarrow==14.0.2`.

The page of the app is tested in Edge or Chrome, without a window and with made up data. If neither is installed, those tests are skipped.

The dress rehearsal is an extra test on real stored prices. The real worker relives past days, and every result must match the replay. In PowerShell:

    $env:COUNCIL_REHEARSAL = "2026-12-14:2026-12-18"
    python -m pytest tests/council/test_rehearsal.py -q -s

On December 31, 2026 the worker relived November 23 to December 30: 28 trading days and 29 trades, without an error. The average difference to the replay was 0.01 R.

## Where things are

| Place | What is there |
|-------|---------------|
| `AegisFX.cmd` | The file to double click |
| `council.py` | The commands |
| `config/council.json` | The frozen design: markets, seats, numbers |
| `execution/council/` | All calculations. Start with `__init__.py`, which gives a reading order. |
| `services/worker/council_worker.py` | The working day |
| `services/worker/council_night.py` | Learning, review and plan |
| `services/worker/council_books.py` | Paper trading and practice orders |
| `services/worker/council_apprentice.py`, `council_month_end.py` | The two apprentices at work |
| `services/worker/council_wiring.py` | Connects the parts, and what practice mode requires |
| `services/worker/council_keeper.py` | Keeps the council at work while the app is open |
| `brokers/oanda_market_data.py` | Reads prices. It cannot send an order. |
| `market_data/ten_year_yield.py` | Reads the yield of the ten year US bond for the second apprentice |
| `dashboard/live/` | The app. Start with `__init__.py`, which gives a reading order. |
| `tests/council/`, `tests/live/` | The tests of the council and of the app |
| `council_journal.db` | Every decision, trade, plan and review. It is the only record, so never delete it. |
| `logs/council_watch.log` | What the council said while the app kept it at work |
| `%LOCALAPPDATA%\AegisFX\council` | Downloaded prices. Safe to delete, they download again. |

## Known limits

* It knows prices and nothing else. It does not read news and does not know when a central bank speaks. Only the second apprentice knows one number more, the yield of the ten year US bond. It reads that once every evening from FRED, the public database of the Federal Reserve Bank of St. Louis. That needs no account, and the request says nothing about you or your account.
* Holidays come from rules in `execution/council/calendar.py`. A market that closes without warning is noticed only because prices stop.
* On paper a stop is filled with a small assumed extra cost. A real stop can be filled much worse in a sudden move.
* The practice account is not the real market. OANDA fills practice orders more kindly than real ones.
* The project sits in a OneDrive folder. If a message says that the database is locked, pause OneDrive for a while.

## Words used here

| Word | Meaning |
|------|---------|
| R | The loss when the protective stop is hit. Plus 2 R means twice that amount was won. |
| Trust | Share of the full size that a market has earned, from 0% to 100% |
| Yield | What a bond pays in a year, in percent of its price. When the yield rises, the bond has lost value. |
| Sharpe | Yearly return divided by its ups and downs. Zero is nothing, 1 is very good. |
| Replay | The same rules on stored prices, day by day, never using a later day |
| Spread | The difference between the buying and the selling price, the main cost of a trade |
| Stop | A price at which the broker closes a losing trade by itself |
| NAV | What the account is worth now, open trades included |
