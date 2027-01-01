"""The AegisFX app: one window that shows the council at work.

Read the modules in this order:

prices   live prices, asked for as seldom as possible
words    every sentence the app can say
daymap   one market day: its map and every vote
facts    the first page as plain data
past     the pages about the past: trades, diary and track record
server   hands all of that to the browser on this computer
run      starts everything and keeps the council at work
page/    the page itself, plain files without any outside parts

The app only reads. It has no way to place an order, and it cannot change
a decision. Start it with: python council.py app
"""
