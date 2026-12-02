' Day 17 apps 2 (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps 2"): the server's day-17 library `resume` for a show after
' a finish is its next episode at 0:00 with `up_next` (docs/EPISODES.md "Day 17: the Library's resume names the next
' episode"). The Roku's title page reads /api/entertainment/availability, not the library, so the resume never reached it
' (item 1's dropped words can't happen here: guarded below). Item 2: a library card carries the `up_next`, and the title
' page names S1 · E4 with its words at once, without /display.

' An episode as [season, episode, mediaId], or "nothing" (Play opens nothing).
function day17bPick(e as dynamic) as dynamic
    if e = invalid then return "nothing"
    return [e.season, e.episode, e.mediaId]
end function

sub day17bTests()
    pct = Chr(160) + "%"
    ' The server's library group (app/routers/library.py): S1 E1-E3 watched to their ends, S1 E4 downloading to this account.
    body = "[{""key"":""series:tt8100001"",""kind"":""series"",""name"":""Mr Halfway"",""title"":{""id"":""tt8100001"",""kind"":""series"",""title"":""Mr Halfway""},"
    body = body + """files"":[],""resume"":{""media"":{""id"":14,""title"":""S01E04""},""season"":1,""episodes"":[4],""position"":0,""duration"":1750,"
    body = body + """up_next"":{""season"":1,""episode"":4,""state"":""downloading"",""progress"":0.4,""episode_title"":""Four"",""words"":""Next: S1 E4 · Four"",""status_words"":""Still downloading: 40% so far""}}},"
    body = body + "{""key"":""series:tt1"",""kind"":""series"",""name"":""Lost"",""title"":{""id"":""tt1"",""kind"":""series"",""title"":""Lost""},""files"":[],"
    body = body + """resume"":{""media"":{""id"":5,""title"":""f""},""season"":1,""episodes"":[2],""position"":300,""duration"":1750}}]"
    cards = csLibraryItems(ParseJson(body))
    up = cards[0].upNext
    eq("d17b library card: keeps the resume's next episode", up, { season: 1, episode: 4, title: "Four", state: "downloading", progress: 0.4, mediaId: 14 })
    eq("d17b library card: a show in progress (no up_next) has none", cards[1].upNext = invalid, true)
    eq("d17b library card: an older server, a film", [csLibraryUpNext(invalid) = invalid, csLibraryUpNext({ media: { id: 3 } }) = invalid], [true, true])

    inv = [
        { season: 1, episode: 1, title: "One", status: "ready", media_ids: [11] },
        { season: 1, episode: 2, title: "Two", status: "ready", media_ids: [12] },
        { season: 1, episode: 3, title: "Three", status: "ready", media_ids: [13] },
        { season: 1, episode: 4, title: "Four", status: "downloading", media_ids: [] },
        { season: 2, episode: 1, title: "Five", status: "ready", media_ids: [21] }
    ]
    local = [
        { media: { id: 11, size: 1 }, position: 1750, duration: 1750 }, { media: { id: 12, size: 1 }, position: 1750, duration: 1750 },
        { media: { id: 13, size: 1 }, position: 1750, duration: 1750 }, { media: { id: 21, size: 1 }, position: 0, duration: 0 }
    ]
    ready = csReadyEpisodes(inv, local)

    ' ----- item 2: the library's word, no /display
    said = csTitleMain("series", inv, ready, local, csUpNextDisplay(up), false)
    print "Day 17b: S1 E4 downloading, from the library card: ask /display "; said.ask; ", Play "; FormatJson(day17bPick(said.primary))
    eq("d17b title: Play S1 · E4 at once, its file", [day17bPick(said.primary), said.label], [[1, 4, 14], ""])
    eq("d17b title: no /display to ask", said.ask, false)
    eq("d17b title: its words (item 1 on the Roku)", said.words, "S1 · E4 is still downloading to your library (40" + pct + "). You can watch what has downloaded so far.")
    readyUp = { season: 1, episode: 4, title: "Four", state: "ready", progress: invalid, mediaId: 14 }
    eq("d17b title: finished since: Play S1 · E4, nothing to say", [day17bPick(csTitleMain("series", inv, ready, local, csUpNextDisplay(readyUp), false).primary), csTitleMain("series", inv, ready, local, csUpNextDisplay(readyUp), false).words], [[1, 4, 14], ""])

    ' ----- guards: without the library's word the page asks, as on day 17 morning
    none = csTitleMain("series", inv, ready, local, csUpNextDisplay(invalid), true)
    eq("d17b guard: no up_next (search's catalog hit, an older server): asks, checking", [none.ask, day17bPick(none.primary), none.label], [true, "nothing", "Next: S1 · E4 · downloading"])
    stale = { season: 1, episode: 5, title: "", state: "downloading", progress: 0.4, mediaId: 15 }
    eq("d17b guard: another episode's up_next is no word on S1 E4", [csTitleMain("series", inv, ready, local, csUpNextDisplay(stale), true).ask], [true])
    other = csTitleMain("series", inv, ready, local, ParseJson("{""next_status"":{""season"":1,""episode"":4,""state"":""downloading"",""media_id"":null,""progress"":0.4}}"), false)
    eq("d17b guard: another account's download still names it and plays nothing", [day17bPick(other.primary), other.words], ["nothing", "S1 · E4 is on its way to your library (40" + pct + "). It plays on this TV once it has finished."])

    ' ----- regression (the hand-off): a part-watched episode resumes whatever the card said
    half = csTitleMain("series", inv, csReadyEpisodes(inv, [{ media: { id: 12, size: 1 }, position: 300, duration: 1750 }]), local, csUpNextDisplay(up), false)
    eq("d17b regression: the hand-off point resumes, nothing asked", [day17bPick(half.primary), half.ask, half.words], [[1, 2, 12], false, ""])
end sub
