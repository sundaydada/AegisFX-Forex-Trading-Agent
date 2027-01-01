"""The council: a self critiquing, self improving trading engine.

Read the modules in this order:

settings      the frozen design, loaded from config/council.json
calendar      which days a market keeps short hours
day_table     half hour prices arranged as one row per trading day
seats         one seat is one version of the trading rule
voting        how seats earn votes, and how votes become one position
inventor      breeds new seats, which count only from their birth on
evidence      what the desk believes about each market, with doubt built in
allocation    how belief becomes risk, inside the approved limits
mind          runs all of the above, one day after another
live          the same rules asked in the middle of a day: what to hold now
chamber       how every seat votes on one day, and what another price would change
critic        compares what happened with what was expected
weak_close    the first apprentice's idea, on trial without money
month_end     the second apprentice's idea, on trial as well
replay        the whole design on past prices, in a few honest numbers
history       the council's own copy of past prices
journal       writes every decision down in plain language

Nothing here talks to a broker. Everything is a calculation, or a write to
the council's own journal and price copy, so all of it can be replayed.
The worker that runs it is services/worker/council_worker.py, and the
guide for people is docs/council_engine.md.
"""
