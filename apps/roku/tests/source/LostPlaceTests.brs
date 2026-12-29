' Lost place (apps/roku/README.md "Lost place"; the web's rule, clearstream-nas/docs/PHONE-REOPEN.md "Unknown place"):
' Search and a deep link open the player with no point of their own, and it asks GET /api/playback/ID. A failed ask
' started the film at 0:00 and its saves wrote over the real place. PlayerScreen.brs is packed beside this file
' (scripts/test.sh); Day16Tests.brs's stage stands in for its nodes and records csNavigate.

' Screen.brs isn't packed: onApiResponse's csTakeResponse hands on the answer as it is.
function csTakeResponse(event as object) as object
    return event.getData()
end function

function lostEventData() as object
    return m.r
end function

' An answer to the last ask, through the player's own onApiResponse.
sub lostAnswer(r as object)
    lostReply("saved", r)
end sub

sub lostReply(id as string, r as object)
    r.id = id
    if r.headers = invalid then r.headers = []
    onApiResponse({ r: r, getData: lostEventData })
end sub

' The loading view's setFocus (fail): which view the remote's keys go to.
sub lostFocus(f as boolean)
    m.focused = f
end sub

' A Search open of a film whose saved point is 40:00 of 50:00, the ask for it on its way.
sub lostStage()
    day16Stage(invalid)
    m.p = { kind: "movie", title: "Film A" }
    m.duration = 3000
    m.position = 0
    m.started = false
    m.SAVE_EVERY = 10
    m.lastOffered = -1000
    m.saveLine = csSaveLine()
    m.nextEpisode = invalid
    m.creditsAt = invalid
    m.clockOffset = invalid
    m.spinner = { visible: true, control: "start" }
    m.savedTimer = { duration: 0.5, control: "stop" }
    m.waiting = 2 ' info + subs, as onParams leaves it
    m.loading = { visible: false, focused: false, setFocus: lostFocus }
    m.savedTries = 0
    m.lostShown = false
    m.keepSaved = false
    m.nasFailed = false
    m.SAVED_WITHIN = 6000
    m.lostName = { text: "" }
    m.lostPlace = { visible: false }
    m.lostList = { itemSelected: -1, jumpToItem: -1, setFocus: day16NoFocus }
end sub

function lostCount(id as string) as integer
    n = 0
    for each a in m.asked
        if a.id = id then n = n + 1
    end for
    return n
end function

' The film plays 60 s from where it started, then Back: the saves that went out.
function lostSavesAfterPlay() as integer
    m.started = true
    m.position = m.sessionStart + 60
    saveProgress(false)
    m.closing = true
    saveProgress(true)
    return lostCount("save") + lostCount("saveclose")
end function

' Base-compatible (onApiResponse and saveProgress only): fails on the default before the fix.
sub lostReproTests()
    busy = { ok: false, status: 503, headers: [{ "retry-after": "1" }], error: "Your NAS is busy." }
    lostStage()
    lostAnswer(busy)
    started = lostCount("session")
    eq("lost repro: a failed ask starts no film (was 0:00 at once)", started, 0)
    ' Only a film that started can play on and save; before the fix it did, and wrote 1:00 over 40:00.
    saves = 0
    if started > 0 then saves = lostSavesAfterPlay()
    eq("lost repro: and nothing saves over the place (was a 0:00 + 60 s save)", saves, 0)
end sub

sub lostPlaceTests()
    lostReproTests()

    ' The rule.
    eq("lost wait: 0.5 s then 1 s, then the card", [csSavedRetryWait(0, []), csSavedRetryWait(1, invalid), csSavedRetryWait(2, [])], [0.5, 1, -1])
    eq("lost wait: Retry-After, any status, at most 2 s", [csSavedRetryWait(0, [{ "Retry-After": "1" }]), csSavedRetryWait(1, [{ "retry-after": "30" }]), csSavedRetryWait(0, [{ "retry-after": "0" }]), csSavedRetryWait(1, [{ "retry-after": "soon" }])], [1, 2, 0.5, 1])
    eq("lost known", [csSavedKnown({ ok: true, data: { position: 0, duration: 0 } }), csSavedKnown({ ok: false, status: 503 }), csSavedKnown({ ok: true, data: invalid }), csSavedKnown(invalid)], [true, false, false, false])
    words = csLostPlaceWords()
    eq("lost words (the web's and the TV's)", [words.title, words.text, words.choices], ["Couldn’t find where you left off", "Your place is kept. Try again in a moment, or play from the start.", ["Play from the start", "Try again", "Close"]])

    ' A lasting 503 with Retry-After: asked again twice, 1 s apart, then the card; nothing plays.
    busy = { ok: false, status: 503, headers: [{ "retry-after": "1" }], error: "Your NAS is busy." }
    lostStage()
    lostAnswer(busy)
    eq("lost 503: waits its Retry-After", [m.savedTimer.duration, m.savedTimer.control, m.lostShown], [1, "start", false])
    onSavedAgain()
    lostAnswer(busy)
    onSavedAgain()
    eq("lost 503: three asks in all", lostCount("saved"), 2)
    lostAnswer(busy)
    eq("lost 503: then the card, Play from the start focused", [m.lostShown, m.lostPlace.visible, m.lostList.jumpToItem, m.loading.visible], [true, true, 0, false])
    eq("lost 503: no film", lostCount("session"), 0)

    ' A dropped connection (no answer, no headers): 0.5 s, then 1 s.
    lost = { ok: false, status: 0, headers: invalid, error: "Can't reach your NAS." }
    lostStage()
    lostAnswer(lost)
    w1 = m.savedTimer.duration
    onSavedAgain()
    lostAnswer(lost)
    eq("lost network: 0.5 s then 1 s", [w1, m.savedTimer.duration], [0.5, 1])
    onSavedAgain()
    lostAnswer({ ok: false, status: 500, error: "Your NAS had a problem." })
    eq("lost network: the card", [m.lostShown, lostCount("session")], [true, 0])

    ' One brief 503, then the answer: the place, no card.
    lostStage()
    lostAnswer(busy)
    onSavedAgain()
    lostAnswer({ ok: true, status: 200, data: { position: 2400, duration: 3000 } })
    eq("lost brief 503: plays from the place", [playerLastStart(), m.lostShown, m.savedTries], ["2400", false, 0])

    ' Healthy and never played: as before, one ask, no wait.
    lostStage()
    lostAnswer({ ok: true, status: 200, data: { position: 2400, duration: 3000 } })
    eq("lost healthy: plays at once from the place", [playerLastStart(), m.savedTimer.control], ["2400", "stop"])
    lostStage()
    lostAnswer({ ok: true, status: 200, data: { position: 0, duration: 0 } })
    eq("lost never played: from the start, and it saves", [playerLastStart(), m.lostShown, lostSavesAfterPlay() > 0], ["0", false, true])

    ' Play from the start: no ask, and no save for the rest of this viewing.
    lostStage()
    showLostPlace()
    lostChoose(0)
    eq("lost play from start: plays at 0", [playerLastStart(), m.lostShown, m.lostPlace.visible, m.keepSaved], ["0", false, false, true])
    eq("lost play from start: never saves", lostSavesAfterPlay(), 0)

    ' Try again: asks once more, and a good answer plays the place.
    lostStage()
    showLostPlace()
    lostChoose(1)
    eq("lost try again: asks", [lostCount("saved"), m.lostShown, m.loading.visible, lostCount("session")], [1, false, true, 0])
    lostAnswer({ ok: true, status: 200, data: { position: 2400, duration: 3000 } })
    eq("lost try again: plays the place", playerLastStart(), "2400")
    ' And a failure again goes back through the retries to the card.
    lostStage()
    showLostPlace()
    lostChoose(1)
    lostAnswer(busy)
    eq("lost try again fails: asks again first", [m.lostShown, m.savedTimer.control], [false, "start"])

    ' Close leaves the player.
    lostStage()
    showLostPlace()
    lostChoose(2)
    eq("lost close: back", [m.navigated.Count(), m.navigated[0].type, lostCount("session")], [1, "back", 0])

    ' The remote: the list takes OK and Up/Down; Back goes on to leave the player; nothing else gets past the card.
    eq("lost keys", [onKeyEvent("back", true), onKeyEvent("options", true), onKeyEvent("play", true)], [false, true, true])

    ' Round 1 (#835): each ask waits 6 s at most, not csHttp's 30 s; the card names the film the loading view named.
    lostStage()
    askSavedPlace()
    eq("lost ask: 6 s at most", [m.asked[0].path, m.asked[0].timeoutMs], ["/api/playback/7", 6000])
    showLostPlace()
    eq("lost card: names the film", m.lostName.text, "Film A")
    lostStage()
    m.p = { kind: "movie" }
    showLostPlace()
    eq("lost card: no name, no line", m.lostName.text, "")

    ' Round 1 (#835), the NAS fully down. Info fails first, then the place: the error stays, no card covers it, and
    ' nothing on a card that isn't there can start a film or ask again.
    down = { ok: false, status: 0, headers: invalid, error: "Can't reach your NAS." }
    lostStage()
    lostReply("info", { ok: false, status: 0, error: "Can't reach your NAS." })
    lostAnswer(down)
    onSavedAgain()
    lostAnswer(down)
    eq("lost down, info first: the error, no card", [m.lostShown, m.lostPlace.visible, m.loading.visible, m.loading.focused, m.loadingStatus.text], [false, false, true, true, "Can't reach your NAS.  Press Back to return."])
    eq("lost down, info first: no wait, no ask", [m.savedTimer.control, lostCount("saved")], ["stop", 0])
    showLostPlace()
    lostChoose(0)
    lostChoose(1)
    eq("lost down, info first: the card never comes", [m.lostShown, m.lostPlace.visible, lostCount("session"), lostCount("saved")], [false, false, 0, 0])

    ' The card is up, then info fails: the card goes, the error has the keys, and its choices do nothing.
    lostStage()
    showLostPlace()
    lostReply("info", { ok: false, status: 0, error: "Can't reach your NAS." })
    eq("lost down, card first: the error replaces it", [m.lostShown, m.lostPlace.visible, m.loading.visible, m.loading.focused, m.loadingStatus.text], [false, false, true, true, "Can't reach your NAS.  Press Back to return."])
    lostChoose(0)
    lostChoose(1)
    onSavedAgain()
    eq("lost down, card first: no film, no ask", [lostCount("session"), lostCount("saved"), m.keepSaved], [0, 0, false])

    ' Info fails while a retry waits: the wait stops and its fire asks nothing.
    lostStage()
    lostAnswer(down)
    lostReply("info", { ok: false, status: 0, error: "Can't reach your NAS." })
    onSavedAgain()
    eq("lost down, waiting: the wait stops, no ask", [m.savedTimer.control, lostCount("saved"), m.lostShown], ["stop", 0, false])

    ' Closed while waiting: no ask after the player has gone, and a late answer starts nothing.
    lostStage()
    lostAnswer(busy)
    m.closing = true
    onSavedAgain()
    lostAnswer({ ok: true, status: 200, data: { position: 2400, duration: 3000 } })
    eq("lost closed: no ask, no film", [lostCount("saved"), lostCount("session")], [0, 0])
end sub

' Solid case 2 (12-28): Back on a paused film sent its unchanged place stamped with the closing time, over a place
' saved on another screen during the pause. A place that didn't change keeps the time it was really watched.
function solidCloseStamp(moved as boolean) as dynamic
    lostStage()
    m.mediaId = 7
    m.started = true
    m.clockOffset = 0
    m.position = 1000
    m.closing = false
    pausedAt = nowSec() - 600
    ' The pause, ten minutes ago: its point (as saveProgress kept it then).
    m.lastPoint = { id: 7, position: csWatchPoint(1000, m.duration, false, csUpNextLeft(m.duration, invalid, m.NEXT_BEFORE_END)), duration: m.duration, at: pausedAt }
    if moved then m.position = 1200
    m.closing = true
    saveProgress(true)
    for each a in m.asked
        if a.id = "saveclose" then return a.body.observed_at - pausedAt
    end for
    return invalid
end function

sub solidPlaceTests()
    eq("solid close: an unchanged paused place keeps the time it was watched (was the closing time, +600)", solidCloseStamp(false), 0)
    moved = solidCloseStamp(true)
    eq("solid close guard: a place that moved is stamped now", moved <> invalid and moved >= 599, true)
    eq("solid csPlaceAt", [csPlaceAt(invalid, 7, 10, 100, 50), csPlaceAt({ id: 7, position: 10, duration: 100, at: 5 }, 7, 10, 100, 50), csPlaceAt({ id: 8, position: 10, duration: 100, at: 5 }, 7, 10, 100, 50), csPlaceAt({ id: 7, position: 11, duration: 100, at: 5 }, 7, 10, 100, 50)], [50, 5, 50, 50])
end sub
