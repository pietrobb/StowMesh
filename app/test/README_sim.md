# Simulators of a careless operator

Every simulator runs a random series of mistakes on one work screen (the careless operator), then a careful operator
finishes the work. After every move and at the end it checks what a person at the reader cannot see: what the server
wrote.

| Simulator | Screen | The careful operator | Checked at the end |
|---|---|---|---|
| `operator_monkey_test.dart` | picking (VY-001) | picks every row from its place | every pick from where the goods lie, into a parcel of the order; each question answered once |
| `count_monkey_test.dart` | counting A-01-02 | enters each thing as it is, finishes the place | the entries are the place as it is; each round finished once |
| `receive_monkey_test.dart` | receiving PR-7 | receives what came, closes with the difference | the lines have what came; each take back took back the last receipt; closed once |

After every move of counting and receiving: no exception, a refusal of the server says so in red, one action writes
one step at most, a scan in a modal window is not lost without a sign, and a step the server wrote is told to the
person (the green message with the new total) or waits for Retry — never written silently.

The moves are weighted by what the screen shows, and the run starts in a random state, so every state gets its
share; with 100+ runs a required state under 5 % fails the run (picking: 3 %).

```
flutter test test/count_monkey_test.dart                                   # 60 runs
MONKEY_SEEDS=1000 MONKEY_STATS=1 flutter test test/receive_monkey_test.dart  # 1000 runs and the table of states
MONKEY_SCREEN=zebra flutter test test/count_monkey_test.dart               # Zebra MC3300x, 320 × 533 dp, font ×1.15
MONKEY_SEED_BASE=4711 flutter test test/count_monkey_test.dart             # other seeds (the gate takes the commit)
```

A failure prints the seed and every action; `--plain-name 'seed 123'` runs it again. A seed that found a fault goes
into the regression seeds of its simulator.

`sim_operator.dart` holds what counting and receiving share: the environment, the actions of a person, the network
moves (a lost answer, a lost reload, a step lost on the way, a 500 page, slow Wi-Fi), impatient and overlapping
presses, the weighted choice and the table of states. The fake server (`fake_server.dart`) refuses in counting and
receiving what the real one refuses (`stowmesh/counting.py`, `stowmesh/receipt.py`).

## Last measured

1000 seeds from base 555101 (commit 823aa5d) plus the regression seeds, Flutter 3.38.6: all runs passed.

| State | count, phone | count, Zebra | receive, phone | receive, Zebra |
|---|---:|---:|---:|---:|
| place | 8.9 % | 8.8 % | 5.7 % | 5.8 % |
| item | 36.1 % | 37.5 % | 39.5 % | 41.0 % |
| quantity | 47.8 % | 46.6 % | 39.2 % | 41.2 % |
| question | 8.2 % | 8.6 % | 6.6 % | 7.0 % |
| Retry | 16.9 % | 17.0 % | 15.1 % | 15.9 % |
| list (not required) | 7.1 % | 7.1 % | 11.4 % | 12.0 % |
| date picker (not required) | — | — | 4.2 % | 0 |

On the Zebra screen the date buttons of receiving sit below the fold of the quantity step, so the careless receiver
never opens the date picker there (S01 is met on the phone only).

## Findings

A fault the simulator finds becomes a test in `found_by_sim_test.dart`, red until the fix, skipped with
`nález Sxx — oprava v main` so that `flutter test` passes; the release gate refuses a skipped test, so a finding
cannot be shipped unnoticed. Until the fix the simulator logs it as a "known finding" and goes on; the fix removes
both.

| | Found by | What the person at the reader meets |
|---|---|---|
| S01 | receive simulator | A scan while the "best before" date picker is open vanishes: no buzz, no word, nothing in the record. |
| S02 | receive simulator | A receipt opened while the answer with its lines is lost shows no lines and no Retry; every scanned item is "not on this receipt". Only Back and opening it again help. |
| S03 | receive simulator | A receipt (or a take back) written while the reload after it is lost shows only the red network error, as if nothing was received; the next try receives it twice. |
| S04 | count simulator | A place finished while the answer is lost, left with Back, opened again from a list that did not reload: every entry is refused with "Lokácia 101 nemá v inventúre 9 otvorené kolo" and nothing says the place has a new round. |
| S05 | receive simulator | The same in receiving: a receipt closed while the answer is lost, left with Back, opened again from a list that did not reload: every receipt is refused with "Príjemka PR-7 je closed" (the status word in English) and nothing says it was closed. |
