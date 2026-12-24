# Limits of the initial cursor inventories

A persistent cursor saves a position so that a later call can continue
reading a stream or table. A loop index can look similar while lasting
only one call. These counts refer to update sites, keyed by case,
function, cell and original line in the frozen math16-test lifts.

The experimental Wayward Eagle inventory retained all 30 advance sites
from the [initial study](cursor-study.md). It classified 26 as indexed
and four as split words. It added 47 sites involving stored state, giving
77 across 36 lifts. The other 118 of its 195 sites were local iterators.
Several updates can operate on the same cursor. These counts measure
detection coverage on the sample. They do not establish how many true
cursors exist or how many sites are safe to rewrite.

For example, in Martin_Wheeler (`3bc06c`), line 29 advances
`array1[v1]` before line 36 reads through the saved position `v3`.
The initial detector expects a lookup followed by an advance.
The experimental inventory recognizes the saved position.

## Cases that need the later stream and layout passes

Line numbers below refer to the original `lift.c` in each case.

| Case | Lines | What prevents recovery |
| --- | --- | --- |
| Music_Producer_II (`8eb242`) | 94–105, 139–165 | A helper optionally consumes one and two extra bytes before returning an updated position. The caller merges that return with an unchanged path and adds one. Recovering `array2[v2]` requires the alternative record lengths. |
| Music_Producer_II (`8eb242`) | 112–137 | The inventory sees local steps of one and two in `v6`. It misses the persistent `array3[v2]` load and writeback around a loop that can consume several commands. |
| NinjaTracker_V2.x (`ea5cbb`) | 171–184 | A zero byte redirects `v22` using the following byte. A high bit can consume an additional byte. The final increment writes `array14[v1]` relative to whichever position reached it. |
| E_Determann (`8db5f6`) | 203–229, 265–281 | The caller reads through `array1[v1]`. Two helpers advance it by one or four on separate branches. One also resets the nested `array2[v1]` cursor. The caller and helpers need a shared model of the lane and branch conditions. |
| E_Determann (`8db5f6`) | 58–71 | Two modulation indices into `table11` move by a variable amount and wrap modulo 32. These are cyclic table positions and should be distinguished from linear record readers. |

The stream analysis follows saved positions through local copies, helper
returns and branch joins. It distinguishes redirects, modular updates and
fixed advances. A lookup alone is insufficient evidence.
For example, Music_Producer_II lines 142 and 156–163 load a selector
from the stream and use it across several tables without advancing it.
