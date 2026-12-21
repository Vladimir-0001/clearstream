' Day 16 apps (clearstream-nas/docs/PLAY-NOW.md "Day 16: apps"): the Roku reads /display's `next_status` and
' `next.episode_title`. S1 E1-E3 watched, S1 E4 still downloading, S2 E1 on the NAS: the server's `next` is S2 E1 (the
' next finished file), so Up next offered S2 E1 and skipped an episode about to arrive. PlayerScreen.brs is packed beside
' this file (scripts/test.sh); its nodes are plain associative arrays, as in Day14Tests.brs.

function day16NoFocus(on as boolean) as boolean
    return true
end function

' Screen.brs isn't packed: a recorder for the player's navigation.
sub csNavigate(action as object)
    if m.navigated = invalid then m.navigated = []
    m.navigated.Push(action)
end sub

sub day16Stage(serverNext as dynamic)
    playerStage()
    m.navigated = []
    m.unattended = 1
    m.confirmNext = false
    m.started = false
    m.NEXT_BEFORE_END = 25
    m.NEXT_COUNTDOWN = 10
    m.duration = 1500
    m.position = 1490
    m.nextDismissed = false
    m.nextSaid = true
    m.ready = []
    m.p = { title: "Mr Halfway", titleId: "tt8100001", season: 1, episode: 3, kind: "series" }
    m.serverNext = serverNext
    m.nextGroup = { visible: false, setFocus: day16NoFocus }
    m.video = { setFocus: day16NoFocus, control: "" }
    m.nextTitle = { text: "" }
    m.nextName = { text: "" }
    m.nextHint = { text: "" }
    m.nextTimer = { control: "stop" }
end sub

sub day16Tests()
    nxt = { media_id: 21, season: 2, episode: 1, last: 1, title: "Mr Halfway", subtitle: "S2 · E1 · Episode 1", episode_title: "Episode 1" }
    status = { season: 1, episode: 4, title: "Four", state: "downloading", media_id: 14, progress: 0.4, released: "2018-09-25" }

    ' `episode_title`: the name alone, read first; the day-8 `subtitle` cut stays for an older server.
    eq("d16 name: episode_title", csNextFromDisplay({ next: nxt }, 13).title, "Episode 1")
    eq("d16 name: a name with its own ' · '", csNextFromDisplay({ next: { media_id: 14, season: 1, episode: 4, subtitle: "S1 · E4 · Part · Two", episode_title: "Part · Two" } }, 13).title, "Part · Two")
    eq("d16 name: none said", csNextFromDisplay({ next: { media_id: 21, season: 2, episode: 1, subtitle: "S2 · E1", episode_title: "" } }, 13).title, "")
    eq("d16 name: an older server's subtitle", csNextFromDisplay({ next: { media_id: 14, season: 1, episode: 4, subtitle: "S1 · E4 · Part Four" } }, 13).title, "Part Four")
    ' A subtitle in the day-15 form ("S1 E4 · Four"), which the day-8 cut at the second " · " reads as no name.
    eq("d16 name: episode_title beside a day-15 subtitle", csNextFromDisplay({ next: { media_id: 14, season: 1, episode: 4, subtitle: "S1 E4 · Four", episode_title: "Four" } }, 13).title, "Four")
    eq("d16 name: a JSON null episode_title", csNextFromDisplay(ParseJson("{""next"":{""media_id"":14,""season"":1,""episode"":4,""subtitle"":""S1 · E4 · Four"",""episode_title"":null}}"), 13).title, "Four")

    ' next_status: on its way and playable now: S1 E4's own file, never S2 E1.
    now = csNextFromStatus({ next: nxt, next_status: status }, 13)
    eq("d16 status: downloading, playable now", [now.mediaId, now.season, now.episode, now.title, csNextWaits(now)], [14, 1, 4, "Four", false])
    eq("d16 status: it asks its saved point", csNextStartAt(now), -1)
    ' Another account's download (no media_id): named, nothing to play.
    hidden = csNextFromStatus(ParseJson("{""next"":{""media_id"":21,""season"":2,""episode"":1,""subtitle"":""S2 · E1""},""next_status"":{""season"":1,""episode"":4,""title"":""Four"",""state"":""downloading"",""media_id"":null,""progress"":0.4}}"), 13)
    eq("d16 status: downloading, not playable", [hidden.mediaId = invalid, hidden.season, hidden.episode, csNextWaits(hidden)], [true, 1, 4, true])
    ' Ready, missing, upcoming, or no next_status (an older server): the server's `next`, as before.
    ready = csNextFromStatus({ next: { media_id: 14, season: 1, episode: 4, subtitle: "S1 · E4 · Four", episode_title: "Four" }, next_status: { season: 1, episode: 4, state: "ready", media_id: 14, progress: 1 } }, 13)
    eq("d16 status: ready", [ready.mediaId, ready.title, csNextWaits(ready)], [14, "Four", false])
    missing = csNextFromStatus({ next: nxt, next_status: { season: 1, episode: 4, state: "missing" } }, 13)
    eq("d16 status: missing keeps the next one on the NAS", [missing.mediaId, missing.season, missing.episode], [21, 2, 1])
    eq("d16 status: an older server", csNextFromStatus({ next: nxt }, 13).mediaId, 21)
    eq("d16 status: none", [csNextFromStatus({ next: invalid, next_status: invalid }, 13) = invalid, csNextFromStatus(invalid, 13) = invalid], [true, true])

    ' Up next's line.
    eq("d16 line", [csNextName(now), csNextName(hidden), csNextName(ready)], ["Four · still downloading (40" + Chr(160) + "%)", "Four · still downloading (40" + Chr(160) + "%)", "Four"])
    eq("d16 line: no progress, no name", [csNextName({ title: "Four", waits: true, progress: invalid }), csNextName({ title: "", downloading: true, progress: 0.5 })], ["Four · still downloading", "Still downloading (50" + Chr(160) + "%)"])

    ' The flow, playable now: the countdown runs and OK opens S1 E4's file.
    day16Stage(now)
    checkNext()
    eq("d16 flow: card", [m.nextGroup.visible, m.nextTitle.text, m.nextName.text, m.nextTimer.control], [true, "Next: " + csEpisodeLabel(1, 4), "Four · still downloading (40" + Chr(160) + "%)", "start"])
    playNext()
    eq("d16 flow: OK opens S1 E4's file", [m.navigated.Count(), m.navigated[0].type, m.navigated[0].params.mediaId, m.navigated[0].params.episode], [1, "replace", 14, 4])

    ' The flow, nothing to play: named, no countdown; OK puts it away and the end goes back, never S2 E1.
    day16Stage(hidden)
    checkNext()
    eq("d16 flow: waiting card", [m.nextGroup.visible, m.nextTitle.text, m.nextHint.text, m.nextTimer.control], [true, "Next: " + csEpisodeLabel(1, 4), csNextWaitHint(), "stop"])
    playNext()
    eq("d16 flow: OK puts it away", [m.navigated.Count(), m.nextGroup.visible, m.nextDismissed], [0, false, true])
    day16Stage(hidden)
    checkNext()
    finished()
    eq("d16 flow: the end goes back", [m.navigated.Count(), m.navigated[0].type], [1, "back"])

    ' Missing (the server's next, S2 E1): as before, the countdown and S2 E1.
    day16Stage(missing)
    checkNext()
    eq("d16 flow: missing, S2 E1 as before", [m.nextTitle.text, m.nextName.text, m.nextTimer.control], ["Next: " + csEpisodeLabel(2, 1), "Episode 1", "start"])
    finished()
    eq("d16 flow: the end plays S2 E1", [m.navigated[0].type, m.navigated[0].params.mediaId], ["replace", 21])

    eq("first full episode counts", m.navigated[0].params.unattended, 1)
    day16Stage(now)
    m.unattended = 2
    checkNext()
    onNextTick()
    finished()
    eq("idle: prompt holds through end", [m.nextTimer.control, m.nextHint.text, m.navigated.Count()], ["stop", "Still watching? OK: next episode", 0])
    m.takenText = ""
    m.tracks = { visible: false }
    onKeyEvent("OK", true)
    eq("OK continues and resets idle", [m.navigated.Count(), m.navigated[0].params.unattended], [1, 0])
end sub
