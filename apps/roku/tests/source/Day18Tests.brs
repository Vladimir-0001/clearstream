' Day 18 apps (clearstream-nas/docs/PLAY-NOW.md "Day 18: apps"):
' - item 4: Continue watching by `played_at`, as the web's continueCards. A show's point always beat its next-up card,
'   whatever the dates, so an episode left part-watched long ago hid the next one after a later finish.

function day18Keys(cards as object) as object
    keys = []
    for each c in cards
        keys.Push(iif(c.action = "title", "next:" + c.titleId, c.mediaId.ToStr()))
    end for
    return keys
end function

sub day18Tests()
    ' ----- item 4
    up = "[{""title"":{""id"":""tt8100001"",""kind"":""series"",""title"":""Mr Halfway""},""show"":""Mr Halfway"",""season"":2,""episode"":4,"
    up = up + """state"":""missing"",""words"":""Next: S2 E4"",""status_words"":""Not on your NAS yet"",""after_media_id"":23,""played_at"":1000}]"
    ups = csNextUpItems(ParseJson(up))
    ' S1 E5 left at 6:40 long ago (500); S2 E3 watched to the end later (1000), S2 E4 not on the NAS; a film at 900.
    points = csContinueItems([
        { media: { id: 7, title: "f" }, position: 300, duration: 1500, played_at: 900, display: { title: "Film", kind: "movie" } },
        { media: { id: 15, title: "f" }, position: 400, duration: 1500, played_at: 500, display: { title: "Mr Halfway", kind: "series", title_id: "tt8100001", subtitle: "S1 E5" } }
    ])
    eq("d18 row: a show's later finish beats its old point (was [7, 15])", day18Keys(csMergeContinue(points, ups)), ["next:tt8100001", "7"])

    ' The family's path: a point from another screen (the hand-off, newer) stays the show's card and plays where it was.
    handoff = csContinueItems([{ media: { id: 24, title: "f" }, position: 300, duration: 1500, played_at: 3000, display: { title: "Mr Halfway", kind: "series", title_id: "tt8100001" } }])
    row = csMergeContinue(handoff, ups)
    eq("d18 regression: the newer hand-off point wins, playing", [row.Count(), row[0].action, row[0].mediaId, row[0].position], [1, "play", 24, 300])

    ' Ties keep the server's order, points first (the web's stable sort); an older server has no next-up list.
    ties = csContinueItems([
        { media: { id: 1, title: "f" }, position: 300, duration: 1500, played_at: 1000, display: { title: "A", kind: "movie" } },
        { media: { id: 2, title: "f" }, position: 300, duration: 1500, played_at: 1000, display: { title: "B", kind: "movie" } }
    ])
    eq("d18 row: ties in order, points first", day18Keys(csMergeContinue(ties, ups)), ["1", "2", "next:tt8100001"])
    eq("d18 row: no next-up list", day18Keys(csMergeContinue(points, invalid)), ["7", "15"])

    ' ----- item 3: the end once the Up next card is due (PlayerScreen's saveProgress, Back's closing save)
    eq("d18 save: a close in the Up next card is the end (was 1490)", day18Closed(1490, 1500, { season: 1, episode: 2 }), 1500)
    eq("d18 save: 40 s left, no card yet", day18Closed(1460, 1500, { season: 1, episode: 2 }), 1460)
    eq("d18 save: the hand-off point mid-episode", day18Closed(600, 1500, { season: 1, episode: 2 }), 600)
    eq("d18 save: no next episode (no card)", day18Closed(1490, 1500, invalid), 1490)
    eq("d18 save: in the card's time but under 85 %", [csWatchPoint(100, 120, true, 25), csWatchPoint(105, 120, true, 25)], [100, 120])
    eq("d18 save: never past the end", csWatchPoint(1600, 1500, false, 25), 1500)

    ' ----- item 2: the title page's honest "airs on..." main button (the web's U17-10)
    ' S1 E1-E3 watched to their ends; S1 E4 listed, not aired.
    inv = [
        { season: 1, episode: 1, title: "One", status: "ready", media_ids: [11] },
        { season: 1, episode: 2, title: "Two", status: "ready", media_ids: [12] },
        { season: 1, episode: 3, title: "Three", status: "ready", media_ids: [13] },
        { season: 1, episode: 4, title: "Four", status: "upcoming", media_ids: [], released: "2099-03-04" }
    ]
    local = [{ media: { id: 11, size: 1 }, position: 1750, duration: 1750 }, { media: { id: 12, size: 1 }, position: 1750, duration: 1750 }, { media: { id: 13, size: 1 }, position: 1750, duration: 1750 }]
    ready = csReadyEpisodes(inv, local)
    soon = csTitleMain("series", inv, ready, local, invalid, false)
    eq("d18 title: the button says when S1 E4 airs (was Play S1 · E1)", [soon.label, soon.primary = invalid, soon.ask], ["S1 · E4 airs Mar 4, 2099", true, false])
    eq("d18 title: its words", soon.words, "S1 · E4 hasn't aired yet: it airs on Mar 4, 2099. Start over plays the show again from S1 · E1.")
    eq("d18 title: Start over is S1 · E1", [soon.start.season, soon.start.episode, soon.start.mediaId], [1, 1, 11])
    ' The server's word (the library's up_next or /display), no date in the list: its date.
    inv[3] = { season: 1, episode: 4, title: "Four", status: "missing", media_ids: [] }
    said = csTitleMain("series", inv, ready, local, { next_status: { season: 1, episode: 4, state: "upcoming", released: "2099-01-02" } }, false)
    eq("d18 title: the server's upcoming", said.label, "S1 · E4 airs Jan 2, 2099")
    ' Guards: missing stays day 17's "Next: ... not downloaded"; a part-watched episode resumes.
    missing = csTitleMain("series", inv, ready, local, invalid, false)
    eq("d18 guard: missing as before", [missing.label, missing.start = invalid], ["Next: S1 · E4 · not downloaded", true])
    half = csTitleMain("series", inv, csReadyEpisodes(inv, [local[0], { media: { id: 12, size: 1 }, position: 300, duration: 1750 }, local[2]]), local, invalid, false)
    eq("d18 guard: a part-watched episode resumes", [half.primary.mediaId, half.start = invalid], [12, true])

    today = csEpochDay(2026, 11, 24)
    eq("d18 words: today, tomorrow, in 3 days", [csAirsWords(2, 5, "2026-11-24", today).label, csAirsWords(2, 5, "2026-11-25T00:00:00", today).label, csAirsWords(2, 5, "2026-11-27", today).label], ["S2 · E5 airs today", "S2 · E5 airs tomorrow", "S2 · E5 airs in 3 days"])
    eq("d18 words: no date, a date gone by", [csAirsWords(2, 5, "", today).said, csAirsWords(2, 5, "2026-11-01", today).label], ["S2 · E5 hasn't aired yet.", "S2 · E5 hasn't aired yet"])
    eq("d18 words: epoch days", [csEpochDay(1970, 1, 1), csEpochDay(2025, 11, 24)], [0, 20416])
end sub

' The closing save's position for a viewing closed at `position` of `duration`, `nextEpisode` the card's (or invalid).
function day18Closed(position as float, duration as float, nextEpisode as dynamic) as dynamic
    playerStage()
    m.duration = duration
    m.started = true
    m.SAVE_EVERY = 10
    m.lastOffered = 0
    m.clockOffset = invalid
    m.NEXT_BEFORE_END = 25
    m.nextEpisode = nextEpisode
    m.position = position
    m.closing = true
    saveProgress(true)
    if m.asked.Count() = 0 then return "no save"
    last = m.asked[m.asked.Count() - 1]
    if last.id <> "saveclose" then return "no closing save"
    return last.body.position
end function
