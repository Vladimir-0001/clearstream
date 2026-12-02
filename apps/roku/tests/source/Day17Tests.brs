' Day 17 apps (clearstream-nas/docs/PLAY-NOW.md "Day 17: apps"):
' - item 1: Home shows GET /api/playback/next-up (a show's next episode not on the NAS after one watched to the end). The
'   Roku showed nothing for it, so the viewer had to find the show. Now: a card that says where the episode is, opens
'   the title page, plays nothing, and the hero says how it gets here.
' - item 2: the title page's main button reads /display's `next_status`. S1 E1-E3 watched to their ends, S1 E4 still
'   downloading, S2 E1 on the NAS: csPrimaryPlay offered "Play S2 · E1", skipping an episode about to arrive.

' An episode as [season, episode, mediaId], or "nothing" (Play opens nothing), so a wrong answer fails, never stops the run.
function day17Pick(e as dynamic) as dynamic
    if e = invalid then return "nothing"
    return [e.season, e.episode, e.mediaId]
end function

sub day17Tests()
    ' ----- item 1: next-up cards
    body = "[{""title"":{""id"":""tt8100001"",""kind"":""series"",""title"":""Mr Halfway"",""poster"":null,""backdrop"":""b.jpg"",""episodes"":[]},"
    body = body + """show"":""Mr Halfway"",""season"":2,""episode"":4,""episode_title"":""Hard Rain"",""state"":""missing"",""progress"":null,"
    body = body + """released"":""2019-03-01"",""words"":""Next: S2 E4 · Hard Rain"",""status_words"":""Not on your NAS yet"",""after_media_id"":23,"
    body = body + """played_at"":1000.5,""display"":{""title"":""Mr Halfway"",""kind"":""series""}},"
    body = body + "{""title"":null,""show"":""X"",""season"":1,""episode"":2,""state"":""missing"",""words"":""Next: S1 E2"",""after_media_id"":5,""played_at"":3},"
    body = body + "{""title"":{""id"":""tt1"",""kind"":""series"",""title"":""Y""},""show"":""Y"",""season"":1,""episode"":2,""state"":""missing"",""words"":""Next: S1 E2"",""after_media_id"":0,""played_at"":2}]"
    ups = csShape("nextup", ParseJson(body))
    eq("d17 next-up: entries with no page are left out", ups.Count(), 1)
    u = ups[0]
    if u = invalid then u = { action: "", kind: "", titleId: "", title: "", mediaId: 0, afterMediaId: 0, subtitle: "", description: "", position: 0, duration: 0 }
    eq("d17 next-up: a title card for the show", [u.action, u.kind, u.titleId, u.title, u.mediaId = invalid, u.afterMediaId], ["title", "series", "tt8100001", "Mr Halfway", true, 23])
    eq("d17 next-up: its words", u.subtitle, "Next: S2 E4 · Hard Rain · Not on your NAS yet")
    eq("d17 next-up: where to get it", u.description, "Not on your NAS yet. Get it with Get & play in Clearstream on your phone or computer.")
    eq("d17 next-up: the hero line has no resume", csHeroMeta(u), "Next: S2 E4 · Hard Rain · Not on your NAS yet")
    eq("d17 note: upcoming", csNextUpNote({ state: "upcoming", status_words: "Airs Mar 4, 2099" }), "Airs Mar 4, 2099")
    eq("d17 note: unknown", csNextUpNote({ state: "unknown", status_words: "Air date unknown" }), "Air date unknown")
    eq("d17 note: another account's download", csNextUpNote({ state: "downloading", status_words: "Still downloading: 40% so far" }), "Still downloading: 40% so far. It plays on this TV once it has finished.")
    eq("d17 next-up: an older server's 404 body", csNextUpItems(invalid).Count(), 0)

    ' Order by finish, one card per show (a show's own point wins).
    points = csContinueItems([
        { media: { id: 31, title: "f" }, position: 300, duration: 1500, played_at: 2000, display: { title: "Larkspur", kind: "series", title_id: "tt8100002" } },
        { media: { id: 7, title: "f" }, position: 300, duration: 1500, played_at: 900, display: { title: "Film", kind: "movie" } }
    ])
    larkspurUp = csNextUpItems(ParseJson("[{""title"":{""id"":""tt8100002"",""kind"":""series"",""title"":""Larkspur""},""show"":""Larkspur"",""season"":2,""episode"":4,""state"":""missing"",""words"":""Next: S2 E4"",""after_media_id"":30,""played_at"":1500}]"))
    merged = csMergeContinue(points, [ups[0], larkspurUp[0]])
    keys = []
    for each c in merged
        keys.Push(iif(c.action = "title", "next:" + c.titleId, c.mediaId.ToStr()))
    end for
    eq("d17 row: by finish, one card per show", keys, ["31", "next:tt8100001", "7"])
    eq("d17 row: no next-up list (older server)", csMergeContinue(points, invalid).Count(), 2)
    eq("d17 row: next-up cards alone make the row", csMergeContinue([], ups).Count(), 1)

    ' Day 16's 0:00 card said "Resume from 0:00" in the hero; a point past 0:00 keeps it.
    zero = csContinueItems([{ media: { id: 8, title: "f" }, position: 0, duration: 1500, display: { title: "Larkspur", subtitle: "S2 E4", kind: "series" }, up_next: { words: "Next: S2 E4 · Naranja", status_words: "" } }])[0]
    eq("d17 hero: the 0:00 next episode", csHeroMeta(zero), "Next: S2 E4 · Naranja")
    eq("d17 hero: a point resumes", csHeroMeta(points[0]), "20 min left · Resume from 5:00")

    ' The family's path: a point from another screen (the hand-off) stays the show's card and plays where it was.
    handoff = csContinueItems([{ media: { id: 24, title: "f" }, position: 300, duration: 1500, played_at: 3000, display: { title: "Mr Halfway", subtitle: "S2 · E4", kind: "series", title_id: "tt8100001", season: 2, episode: 4 } }])
    row = csMergeContinue(handoff, ups)
    eq("d17 regression: the hand-off point, once, playing", [row.Count(), row[0].action, row[0].mediaId, row[0].position], [1, "play", 24, 300])

    ' ----- item 2: the title page's main button
    pct = Chr(160) + "%"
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
    before = csPrimaryPlay("series", ready, local)
    eq("d17 title: day 16 offered S2 E1", day17Pick(before), [2, 1, 21])

    checking = csTitleMain("series", inv, ready, local, invalid, true)
    eq("d17 title: before /display, S1 E4 is named and nothing plays", [day17Pick(checking.primary), checking.label, checking.ask, day17Pick(checking.lastDone)], ["nothing", "Next: S1 · E4 · downloading", true, [1, 3, 13]])
    eq("d17 title: before /display, no claim", checking.words, "S1 · E4 is on its way to your library. Checking whether it can play yet...")

    status = { season: 1, episode: 4, title: "Four", state: "downloading", media_id: 14, progress: 0.4 }
    print "Day 17: S1 E4 downloading, the title page's Play before: "; FormatJson(day17Pick(before)); ", now (playable): "; FormatJson(day17Pick(csTitleMain("series", inv, ready, local, { next_status: status }, false).primary))
    now = csTitleMain("series", inv, ready, local, { next_status: status }, false)
    eq("d17 title: downloading, playable now: Play S1 E4's file", [day17Pick(now.primary), now.label], [[1, 4, 14], ""])
    eq("d17 title: its words", now.words, "S1 · E4 is still downloading to your library (40" + pct + "). You can watch what has downloaded so far.")

    other = csTitleMain("series", inv, ready, local, ParseJson("{""next_status"":{""season"":1,""episode"":4,""state"":""downloading"",""media_id"":null,""progress"":0.4}}"), false)
    eq("d17 title: another account's download: named, nothing plays", [day17Pick(other.primary), other.label], ["nothing", "Next: S1 · E4 · downloading · 40" + pct])
    eq("d17 title: it plays once finished", other.words, "S1 · E4 is on its way to your library (40" + pct + "). It plays on this TV once it has finished.")

    gone = csTitleMain("series", inv, ready, local, { next_status: { season: 1, episode: 4, state: "missing" } }, false)
    eq("d17 title: missing with S2 E1 on the NAS: Play S2 E1, as before", day17Pick(gone.primary), [2, 1, 21])
    eq("d17 title: and says why", gone.words, "S1 · E4 isn't in your library yet, so Play starts S2 · E1, the next one you have.")

    short = [inv[0], inv[1], inv[2], { season: 1, episode: 4, title: "Four", status: "missing", media_ids: [] }]
    shortReady = csReadyEpisodes(short, local)
    last = csTitleMain("series", short, shortReady, local, invalid, false)
    eq("d17 title: missing, nothing later: named, where to get it", [day17Pick(last.primary), last.label], ["nothing", "Next: S1 · E4 · not downloaded"])
    eq("d17 title: missing words", last.words, "S1 · E4 isn't in your library yet. Get it with Get & play in Clearstream on your phone or computer.")

    fresh = csTitleMain("series", inv, ready, local, { next_status: { season: 1, episode: 4, state: "ready", media_id: 14 } }, false)
    eq("d17 title: finished since the list: Play S1 E4", [day17Pick(fresh.primary), fresh.words], [[1, 4, 14], ""])

    soon = csTitleMain("series", [inv[0], inv[1], inv[2], { season: 1, episode: 4, status: "upcoming", media_ids: [] }], csReadyEpisodes([inv[0], inv[1], inv[2]], local), local, invalid, false)
    ' Day 18 (item 2): not aired yet names when, plays nothing, and Start over is S1 · E1 (Day18Tests.brs).
    eq("d17 title: not aired yet", [soon.ask, day17Pick(soon.primary), day17Pick(soon.start)], [false, "nothing", [1, 1, 11]])

    ' Guards: a resume point, a ready next episode and a film are as they were, and /display isn't asked.
    half = csTitleMain("series", inv, csReadyEpisodes(inv, [{ media: { id: 12, size: 1 }, position: 300, duration: 1750 }]), local, invalid, false)
    eq("d17 guard: a half-watched episode resumes", [day17Pick(half.primary), half.ask], [[1, 2, 12], false])
    readyInv = [inv[0], inv[1], inv[2], { season: 1, episode: 4, title: "Four", status: "ready", media_ids: [14] }, inv[4]]
    readyLocal = [local[0], local[1], local[2], { media: { id: 14, size: 1 }, position: 0, duration: 0 }, local[3]]
    next4 = csTitleMain("series", readyInv, csReadyEpisodes(readyInv, readyLocal), readyLocal, invalid, false)
    eq("d17 guard: S1 E4 on the NAS: Play S1 E4", [day17Pick(next4.primary), next4.ask, next4.words], [[1, 4, 14], false, ""])
    film = csTitleMain("movie", invalid, [], [{ media: { id: 3, size: 10 }, position: 0, duration: 0 }], invalid, false)
    eq("d17 guard: a film", [film.primary.mediaId, film.ask], [3, false])
end sub
