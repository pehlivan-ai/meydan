# Pauses (`meydan.pauses`)

Available since v0.108.1 (extra `runtime`). **Status: experimental.** The runtime uses it by
itself: there is nothing to turn on, and no migration.

Python now and then stops the whole process to look for garbage: objects that point at each other
and that nothing else uses. A full collection goes through every object Python knows. No turn, no
webhook and no screen runs meanwhile. An app with its libraries has hundreds of thousands of
objects before anyone writes to it, almost all of them there until the process ends.

So the runtime does two things when it starts:

- **It freezes what is there.** One collection, then `gc.freeze()`: what the app loaded is left out
  of every later collection. New garbage is still found.
- **It counts the stops** and logs them each hour: how many full collections, the longest, and the
  part of the time they took. A stop of 100 ms or more makes that line a warning.

## Efficiency gains

An app with all its libraries loaded (260,000 objects), on a laptop. The work makes many objects on
purpose, so an ordinary app gains less time. What matters is the longest stop.

| The same work | Time | Longest stop |
|---|---|---|
| before | 2,928 ms | 128 ms |
| frozen | 359 ms | 8 ms |

On a small shared processor each stop is longer.

## What to choose

| Your situation | Do this | Why |
|---|---|---|
| One app in a process | Nothing | the first runtime that starts freezes it |
| You want to see the effect in your own app first | `RuntimeConfig(freeze_startup=False)` for a day, then leave it out | the hourly line is there either way: compare the longest stop |
| Several runtimes in a process, and you want no freeze | `freeze_startup=False` in each of them | the first runtime with `True` freezes the whole process |
| A process that adds apps while it runs | `pauses.freeze(again=True)` after you add a group of them, in a quiet moment | what came after the first freeze is still looked through. Each freeze stops the process once, and circles alive at that moment are never freed: do not call it for each message or each request |
| The hourly line still shows long stops | look for what your app keeps in memory (caches, big lists) | only what was there at the start is frozen |

A frozen object is freed as usual when nothing uses it. Only a circle of frozen objects stays. For
that reason, start the runtime when the app is built.

## One process, one collector

The collector belongs to the process, not to an app. On a [Meydan App
platform](wake.md#meydan-app-platforms) with many apps in one process, each stop is everybody's, and
without a freeze it grows with every app. That is why the freeze and the count are made once for a
process.

## Settings

| `RuntimeConfig` | Default | |
|---|---|---|
| `freeze_startup` | `True` | freeze what was loaded, when the first runtime starts |
| `pauses_log_s` | 3600 | how often the stops are logged (logger `meydan.pauses`) |

To send the numbers somewhere else, call `pauses.taken()`: it gives what was counted since the last
call, so use it or the log, not both.

## Sources

- Python: [`gc.freeze`](https://docs.python.org/3/library/gc.html#gc.freeze). Made for `fork`, "or
  to speed up collection" ([What's New in 3.7](https://docs.python.org/3/whatsnew/3.7.html)).
- Web apps that do the same after their start:
  [Close](https://making.close.com/posts/taming-the-python-gc/),
  [Rippling](https://www.rippling.com/blog/the-garbage-collector-fights-back).
